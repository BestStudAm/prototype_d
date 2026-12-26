import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useBlocker, useNavigate, useParams } from "react-router-dom";
import {
  api, ApiError, download, queued, type Citation, type Document, type History,
  type Job, type Page, type Proposal, type Version,
} from "../api/client";
import { Button, Loading, Panel, Problem, useAction } from "../components/ui";
import { Comparison } from "../components/Comparison";
import { JobProgress } from "../features/JobProgress";
import { MarkdownEditor, MarkdownPreview, safeLink, type Selection } from "../features/Markdown";
import { PromptSelect } from "../features/Prompts";

function SourcesPanel({ path, version }: { path: string; version: string }) {
  const sources = useQuery({ queryKey: ["sources", path, version],
    queryFn: ({ signal }) => api<Citation[]>(`${path}/sources?version_id=${version}`, { signal }) });
  return <Panel title="Источники">
    {sources.isPending && <Loading />}<Problem error={sources.error} />
    {sources.data?.length === 0 && <p className="muted">У этой версии нет автоматически привязанных источников.</p>}
    <ul className="rows citations">{sources.data?.map((row) => {
      const label = `${row.path}:${row.start_line}–${row.end_line}`;
      const href = row.url ? safeLink(row.url) : "";
      return <li key={`${row.section_key}:${row.chunk_id}`}><div>
        {href ? <a href={href} target="_blank" rel="noopener noreferrer">{label}</a> : <span>{label}</span>}
        <small title={row.commit_sha}>{row.section_key} · {row.commit_sha.slice(0, 12)}</small>
      </div></li>;
    })}</ul>
  </Panel>;
}

function VersionHistory({ path, current, dirty, onRestore }: {
  path: string; current: Version; dirty: boolean; onRestore: (row: Version) => void;
}) {
  const [offset, setOffset] = useState(0);
  const [choice, setChoice] = useState("");
  const [confirm, setConfirm] = useState(false);
  const action = useAction();
  const versions = useQuery({
    queryKey: ["history", path, current.id, offset],
    queryFn: ({ signal }) => api<Page<History>>(`${path}/versions?offset=${offset}`, { signal }),
  });
  const older = useQuery({ queryKey: ["version", path, choice], enabled: !!choice,
    queryFn: ({ signal }) => api<Version>(`${path}/versions/${choice}`, { signal }) });
  return <Panel title="История версий">
    {versions.isPending && <Loading />}<Problem error={versions.error} />
    <ul className="rows">{versions.data?.items.map((row) => <li key={row.id}>
      <Button onClick={() => { setChoice(row.id); setConfirm(false); }}>Версия {row.version_number}</Button>
      <span className="muted" title={row.commit_sha}>{row.change_type} · {row.commit_sha.slice(0, 8)}</span>
    </li>)}</ul>
    <div className="actions">
      {offset > 0 && <Button onClick={() => setOffset(offset - 20)}>Назад</Button>}
      {versions.data && offset + 20 < versions.data.total && <Button onClick={() => setOffset(offset + 20)}>Далее</Button>}
    </div>
    {choice && older.isPending && <Loading />}<Problem error={older.error} />
    {older.data && <>
      <Comparison before={older.data.content} after={current.content}
        beforeTitle={`Версия ${older.data.version_number}`} afterTitle={`Текущая версия ${current.version_number}`} />
      <div className="actions">
        <Button onClick={() => void action.run(() => download(`${path}/export?version_id=${choice}`, "CodeAtlas"))}>
          Экспорт этой версии</Button>
        <Button disabled={dirty || choice === current.id || action.busy} onClick={() => {
          if (!confirm) { setConfirm(true); return; }
          void action.run(async () => {
            onRestore(await api<Version>(`${path}/versions/${choice}/restore`, {
              method: "POST", body: { base_version_id: current.id },
            }));
            setConfirm(false);
          });
        }}>{confirm ? "Подтвердить восстановление" : "Восстановить как новую"}</Button>
        {confirm && <Button onClick={() => setConfirm(false)}>Отмена</Button>}
      </div>
      <SourcesPanel path={path} version={older.data.id} />
    </>}
    <Problem error={action.error} />
  </Panel>;
}

async function selectionHash(text: string) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function Assistant({ path, version, dirty, selection, updated }: {
  path: string; version: Version; dirty: boolean; selection: Selection; updated: (row: Version) => void;
}) {
  const [jobId, setJob] = useState("");
  const [proposalId, setProposal] = useState("");
  const [prompt, setPrompt] = useState("");
  const [instruction, setInstruction] = useState("");
  const action = useAction();
  const proposalPath = `${path}/proposals/${proposalId}`;
  const proposal = useQuery({ queryKey: ["proposal", proposalPath], enabled: !!proposalId,
    queryFn: ({ signal }) => api<Proposal>(proposalPath, { signal }) });
  const proposalBase = useQuery({ queryKey: ["version", path, proposal.data?.base_version_id],
    enabled: !!proposal.data && proposal.data.base_version_id !== version.id,
    queryFn: ({ signal }) => api<Version>(`${path}/versions/${proposal.data?.base_version_id}`, { signal }) });
  const selected = version.content.slice(selection.from, selection.to);
  function start(rewrite: boolean) {
    const base = { base_version_id: version.id, prompt_id: prompt || null, instruction };
    void action.run(async () => {
      const request = rewrite ? {
        ...base, start_utf16: selection.from, end_utf16: selection.to,
        selected_text: selected, selection_hash: await selectionHash(selected),
      } : base;
      const row = await queued(`${path}/${rewrite ? "rewrite-selection" : "regenerate"}`, request);
      setProposal(""); setJob(row.job_id);
    });
  }
  function done(job: Job) {
    if (typeof job.result?.proposal_id === "string") setProposal(job.result.proposal_id);
  }
  const shown = proposal.data;
  const before = shown?.base_version_id === version.id ? version.content : proposalBase.data?.content;
  return <Panel title="ИИ-предложения">
    <p className="muted">{dirty ? "Сначала сохраните изменения." : selected ?
      `Выделено: ${selected.length} ед. UTF-16` : "Выделите фрагмент в редакторе для точечной правки."}</p>
    <PromptSelect value={prompt} onChange={setPrompt} />
    <label>Инструкция<textarea value={instruction} onChange={(e) => setInstruction(e.target.value)}
      maxLength={600} rows={2} /></label>
    <div className="actions">
      <Button disabled={action.busy || dirty || !selected || selected.length > 2000}
        onClick={() => start(true)}>Предложить замену</Button>
      <Button disabled={action.busy || dirty} onClick={() => start(false)}>Перегенерировать</Button>
    </div>
    {jobId && <JobProgress key={jobId} id={jobId} onDone={done} />}
    {proposalId && proposal.isPending && <Loading />}<Problem error={proposal.error ?? proposalBase.error} /><Problem error={action.error} />
    {shown && <div className="stack">
      {before === undefined ? <Loading /> : <Comparison before={shown.selection ?
        before.slice(shown.selection.start_utf16, shown.selection.end_utf16) : before} after={shown.replacement} />}
      {shown.base_version_id !== version.id && shown.status === "pending" && <p>Предложение устарело.</p>}
      <div className="actions">
        <Button className="primary" disabled={dirty || action.busy || shown.status !== "pending" || shown.base_version_id !== version.id}
          onClick={() => void action.run(async () => {
            updated(await api<Version>(`${proposalPath}/apply`, { method: "POST" })); await proposal.refetch();
          })}>Принять</Button>
        <Button disabled={action.busy || shown.status !== "pending"} onClick={() => void action.run(async () => {
          await api(`${proposalPath}/reject`, { method: "POST" }); await proposal.refetch();
        })}>Отклонить</Button>
      </div>
      {shown.status !== "pending" && <p role="status">{shown.status === "applied" ? "Предложение принято" : "Предложение отклонено"}</p>}
    </div>}
  </Panel>;
}

function Editor({ data, path }: { data: Document; path: string }) {
  const [version, setVersion] = useState(data.version);
  const [text, setText] = useState(data.version.content);
  const [range, setRange] = useState<Selection>({ from: 0, to: 0 });
  const [preview, setPreview] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [reloading, setReloading] = useState(false);
  const action = useAction();
  const navigate = useNavigate();
  const dirty = text !== version.content;
  const blocker = useBlocker(dirty);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  function updated(next: Version) {
    setVersion(next); setText(next.content); setRange({ from: 0, to: 0 });
  }
  function save(event: FormEvent) {
    void action.run(async () => {
      updated(await api<Version>(path, { method: "PATCH", body: { content: text, base_version_id: version.id } }));
    }, event);
  }
  return <><div className="page-title"><Link to={`/projects/${data.project_id}`}>← Проект</Link><h1>{data.title}</h1>
    <p className="muted">Версия {version.version_number} · {dirty ? "Есть несохранённые изменения" : "Сохранено"}</p></div>
    {blocker.state === "blocked" && <div className="panel" role="alert">
      <p>Уйти и потерять несохранённые изменения?</p><div className="actions">
        <Button onClick={() => blocker.reset()}>Остаться</Button><Button onClick={() => blocker.proceed()}>Уйти без сохранения</Button>
      </div></div>}
    <div className="grid-editor">
      <div className="stack">
        <Panel title="Markdown">
          <form onSubmit={save} className="stack">
            <div className="actions">
              <Button className="primary" type="submit" disabled={!dirty || action.busy}>Сохранить</Button>
              <Button aria-pressed={preview} onClick={() => setPreview(!preview)}>Предпросмотр</Button>
              <Button onClick={() => void action.run(() => download(`${path}/export?version_id=${version.id}`, data.title))}>
                Экспорт Markdown</Button>
            </div>
            <MarkdownEditor key={version.id} initial={version.content} onChange={setText} onSelection={setRange} />
          </form>
          <Problem error={action.error} />
          {action.error instanceof ApiError && action.error.status === 409 &&
            <Button onClick={() => setReloading(true)}>Загрузить новую версию</Button>}
          {reloading && <div className="actions"><span>Отбросить локальный текст?</span><Button onClick={() =>
            void action.run(async () => { updated((await api<Document>(path)).version); setReloading(false); })}>Загрузить</Button>
            <Button onClick={() => setReloading(false)}>Отмена</Button></div>}
          {preview && <MarkdownPreview text={text} />}
        </Panel>
        <VersionHistory path={path} current={version} dirty={dirty} onRestore={updated} />
      </div>
      <aside className="stack">
        <Assistant path={path} version={version} dirty={dirty} selection={range} updated={updated} />
        <SourcesPanel path={path} version={version.id} />
        {!deleting ? <Button disabled={dirty} onClick={() => setDeleting(true)}>Удалить документ</Button> :
          <div className="actions"><Button disabled={action.busy} onClick={() => void action.run(async () => {
            await api(path, { method: "DELETE" }); navigate(`/projects/${data.project_id}`);
          })}>Подтвердить удаление</Button><Button onClick={() => setDeleting(false)}>Отмена</Button></div>}
      </aside>
    </div>
  </>;
}

export function DocumentPage() {
  const { id } = useParams();
  const path = `/documents/${id}`;
  const data = useQuery({ queryKey: ["document", id], queryFn: ({ signal }) => api<Document>(path, { signal }) });
  if (data.isPending) return <Loading />;
  if (!data.data) return <Problem error={data.error} />;
  return <Editor data={data.data} path={path} />;
}
