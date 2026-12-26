import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  api, ApiError, queued, type DocumentItem, type Fragment, type Generate, type Job,
  type Page, type Project, type Relation, type SourceFile, type Symbol, type Tree,
} from "../api/client";
import { Button, Loading, Panel, Problem, useAction } from "../components/ui";
import { JobProgress } from "../features/JobProgress";
import { PromptSelect } from "../features/Prompts";

type Settings = Pick<Project, "name" | "repository_url" | "default_branch">;
function ProjectForm({ row, onSaved }: { row?: Settings; onSaved: (data: Settings) => Promise<void> }) {
  const action = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    const form = e.currentTarget;
    const data = new FormData(form);
    void action.run(async () => {
      await onSaved({ name: String(data.get("name")), repository_url: String(data.get("url")),
        default_branch: String(data.get("branch")) });
      if (!row) form.reset();
    }, e);
  }
  return <form className="stack" onSubmit={submit}>
    <label>Название проекта<input name="name" required maxLength={120} defaultValue={row?.name} /></label>
    <label>URL репозитория<input name="url" required type="url" placeholder="https://github.com/owner/repo"
      defaultValue={row?.repository_url} /></label>
    <label>Ветка<input name="branch" required defaultValue={row?.default_branch ?? "main"} /></label>
    <Button className="primary" type="submit" disabled={action.busy}>{row ? "Сохранить настройки" : "Создать проект"}</Button>
    <Problem error={action.error} />
  </form>;
}

export function ProjectsPage() {
  const navigate = useNavigate();
  const [offset, setOffset] = useState(0);
  const projects = useQuery({ queryKey: ["projects", offset],
    queryFn: ({ signal }) => api<Page<Project>>(`/projects?offset=${offset}`, { signal }) });
  return <><div className="page-title"><p className="eyebrow">Рабочее пространство</p><h1>Проекты</h1></div>
    <div className="grid-two"><Panel title="Ваши репозитории">
      {projects.isPending && <Loading />}<Problem error={projects.error} />
      {projects.data?.items.length === 0 && <p className="muted">Проектов пока нет. Добавьте публичный Python-репозиторий.</p>}
      <ul className="rows">{projects.data?.items.map((row) => <li key={row.id}>
        <Link to={`/projects/${row.id}`}>{row.name}</Link><span className="muted">{row.default_branch}</span>
      </li>)}</ul>
      <Pager offset={offset} total={projects.data?.total ?? 0} step={20} onChange={setOffset} />
    </Panel><Panel title="Новый проект"><ProjectForm onSaved={async (body) => {
      const row = await api<Project>("/projects", { method: "POST", body });
      await projects.refetch();
      navigate(`/projects/${row.id}`);
    }} /></Panel></div></>;
}

function Pager({ offset, total, step, onChange }: { offset: number; total: number; step: number; onChange: (offset: number) => void }) {
  if (!offset && total <= step) return null;
  return <div className="actions">
    <Button disabled={!offset} onClick={() => onChange(Math.max(0, offset - step))}>Назад</Button>
    <Button disabled={offset + step >= total} onClick={() => onChange(offset + step)}>Далее</Button>
  </div>;
}

type TreeNode = { dirs: Map<string, TreeNode>; files: SourceFile[] };
function TreeItems({ node, selected, pick }: { node: TreeNode; selected: string; pick: (id: string) => void }) {
  return <ul className="file-tree">
    {[...node.dirs].map(([name, child]) => <li key={name}><details open>
      <summary>{name}/</summary><TreeItems node={child} selected={selected} pick={pick} />
    </details></li>)}
    {node.files.map((file) => <li key={file.id}><button type="button" aria-pressed={file.id === selected}
      onClick={() => pick(file.id)}>{file.relative_path.split("/").at(-1)}
      {file.parse_status === "failed" && <span className="problem"> · Ошибка анализа</span>}</button></li>)}
  </ul>;
}

function ProjectTree({ tree, file, pick }: { tree: Tree; file: string; pick: (id: string) => void }) {
  const root: TreeNode = { dirs: new Map(), files: [] };
  for (const row of tree.files) {
    let node = root;
    for (const part of row.relative_path.split("/").slice(0, -1)) {
      if (!node.dirs.has(part)) node.dirs.set(part, { dirs: new Map(), files: [] });
      node = node.dirs.get(part)!;
    }
    node.files.push(row);
  }
  return <><p className="muted">{tree.branch} · <code title={tree.commit_sha}>{tree.commit_sha.slice(0, 12)}</code></p>
    {tree.files.length ? <TreeItems node={root} selected={file} pick={pick} /> : <p>Нет файлов.</p>}</>;
}

function SymbolDetails({ id, onSelect }: { id: string; onSelect: (id: string) => void }) {
  const [direction, setDirection] = useState("out");
  const detail = useQuery({ queryKey: ["symbol", id], queryFn: async ({ signal }) => {
    const [symbol, fragment] = await Promise.all([
      api<Symbol>(`/symbols/${id}`, { signal }), api<Fragment>(`/symbols/${id}/fragment`, { signal }),
    ]);
    return { symbol, fragment };
  } });
  const relations = useQuery({ queryKey: ["relations", id, direction], queryFn: ({ signal }) =>
    api<{ items: Relation[] }>(`/symbols/${id}/relations?direction=${direction}`, { signal }) });
  return <Panel title="Сущность">
    {detail.isPending && <Loading />}<Problem error={detail.error} />
    {detail.data && <><h3>{detail.data.symbol.qualified_name}</h3>
      <p className="muted">{detail.data.fragment.path}:{detail.data.fragment.start_line}–{detail.data.fragment.end_line}</p>
      <pre>{detail.data.fragment.text}</pre></>}
    <label>Связи<select value={direction} onChange={(e) => setDirection(e.target.value)}>
      <option value="out">Исходящие</option><option value="in">Входящие</option>
    </select></label>
    {relations.isPending && <Loading />}<Problem error={relations.error} />
    {relations.data?.items.length === 0 && <p className="muted">Нет связей.</p>}
    <ul className="rows">{relations.data?.items.map((edge) => <li key={edge.id}>
      <Button onClick={() => onSelect(edge.id)}>{edge.kind} · строка {edge.line}</Button>
      {edge.confidence !== "resolved" && <span className="badge">Предположение</span>}
    </li>)}</ul>
  </Panel>;
}

function GenerateForm({ path, tree, file, symbol, onQueued }: {
  path: string; tree: Tree; file?: SourceFile; symbol?: Symbol; onQueued: (jobId: string) => void;
}) {
  const action = useAction();
  const [target, setTarget] = useState("project");
  const [prompt, setPrompt] = useState("");
  function submit(e: FormEvent<HTMLFormElement>) {
    const data = new FormData(e.currentTarget);
    const kind = symbol?.kind === "property" ? "method" : symbol?.kind;
    const body: Generate = {
      snapshot_id: tree.snapshot_id, target_kind: target === "symbol" ? kind as Generate["target_kind"] :
        target === "file" ? "file" : "project",
      target_key: target === "file" ? file?.id : target === "symbol" ? symbol?.id : undefined,
      document_type: target === "project" ? "overview" : "symbol", prompt_id: prompt || null,
      instruction: String(data.get("instruction")),
    };
    void action.run(async () => onQueued((await queued(`${path}/documents/generate`, body)).job_id), e);
  }
  return <form className="stack" onSubmit={submit}>
    <label>Цель<select value={target} onChange={(e) => setTarget(e.target.value)}>
      <option value="project">Обзор проекта</option>
      {file && <option value="file">Выбранный файл</option>}
      {symbol && ["module", "class", "function", "method", "property"].includes(symbol.kind) &&
        <option value="symbol">Выбранная сущность</option>}
    </select></label>
    <PromptSelect value={prompt} onChange={setPrompt} />
    <label>Уточнение<textarea name="instruction" rows={2} maxLength={600} /></label>
    <Button className="primary" type="submit" disabled={action.busy}>Сгенерировать Markdown</Button>
    <Problem error={action.error} />
  </form>;
}

function ImportProjectDialog({ row, onClose, onImport }: {
  row: Project; onClose: () => void; onImport: () => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const action = useAction();
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => { if (node?.open) node.close(); };
  }, []);
  return <dialog ref={dialog} className="panel" aria-labelledby="import-title" onCancel={(event) => {
    event.preventDefault();
    if (!action.busy) onClose();
  }}><div className="stack">
    <h2 id="import-title">Импорт репозитория</h2>
    <p>{row.repository_url} · {row.default_branch}</p>
    <Problem error={action.error} />
    <div className="actions">
      <Button className="primary" disabled={action.busy} onClick={() => void action.run(onImport)}>Начать импорт</Button>
      <Button disabled={action.busy} onClick={onClose}>Отмена</Button>
    </div>
  </div></dialog>;
}

export function ProjectPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const path = `/projects/${id}`;
  const [fileId, setFile] = useState("");
  const [symbolId, setSymbol] = useState("");
  const [symbolOffset, setSymbolOffset] = useState(0);
  const [docOffset, setDocOffset] = useState(0);
  const [importJob, setImportJob] = useState("");
  const [genJob, setGenJob] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmImport, setConfirmImport] = useState(false);
  const action = useAction();
  const project = useQuery({ queryKey: ["project", id], queryFn: ({ signal }) => api<Project>(path, { signal }) });
  const tree = useQuery({ queryKey: ["tree", id], enabled: !!project.data, queryFn: async ({ signal }) => {
    try { return await api<Tree>(`${path}/tree`, { signal }); }
    catch (e) { if (e instanceof ApiError && e.code === "snapshot_not_found") return null; throw e; }
  } });
  const docs = useQuery({ queryKey: ["docs", id, docOffset], enabled: !!project.data,
    queryFn: ({ signal }) => api<Page<DocumentItem>>(`${path}/documents?offset=${docOffset}`, { signal }) });
  const snapshot = tree.data?.snapshot_id;
  const symbols = useQuery({
    queryKey: ["symbols", id, snapshot, fileId, symbolOffset], enabled: !!snapshot && !!fileId,
    queryFn: ({ signal }) => api<Page<Symbol>>(
      `${path}/symbols?snapshot_id=${snapshot}&file_id=${fileId}&offset=${symbolOffset}`, { signal }),
  });
  const chosenSymbol = useQuery({ queryKey: ["symbol-metadata", symbolId], enabled: !!symbolId,
    queryFn: ({ signal }) => api<Symbol>(`/symbols/${symbolId}`, { signal }) });
  function imported(job: Job) {
    const next = job.result?.analysis_job_id ?? job.result?.index_job_id;
    if (typeof next === "string") setImportJob(next);
    setFile(""); setSymbol(""); setSymbolOffset(0);
    void tree.refetch();
  }
  function generated(job: Job) {
    void docs.refetch();
    const doc = job.result?.document_id;
    if (typeof doc === "string") navigate(`/documents/${doc}`);
  }
  if (project.isPending) return <Loading />;
  if (!project.data) return <Problem error={project.error} />;
  const row = project.data;
  const file = tree.data?.files.find((item) => item.id === fileId);
  let structure: ReactNode = <p className="muted">Импортируйте репозиторий, чтобы увидеть исходники.</p>;
  if (tree.data) structure = <ProjectTree tree={tree.data} file={fileId}
    pick={(selected) => { setFile(selected); setSymbol(""); setSymbolOffset(0); }} />;
  return <><div className="page-title"><Link to="/">← Все проекты</Link><h1>{row.name}</h1>
    <p className="muted">{row.repository_url}</p></div>
    <div className="grid-work">
      <div className="stack">
        <Panel title="Импорт">
          <Button className="primary" onClick={() => setConfirmImport(true)}>Импортировать репозиторий</Button>
          {confirmImport && <ImportProjectDialog row={row} onClose={() => setConfirmImport(false)} onImport={async () => {
            setImportJob((await queued(`${path}/import`)).job_id);
            setConfirmImport(false);
          }} />}
          <Problem error={action.error} />
          {importJob && <JobProgress key={importJob} id={importJob} onDone={imported} />}
        </Panel>
        <Panel title="Дерево проекта">{tree.isPending ? <Loading /> : tree.error ? <Problem error={tree.error} /> : structure}</Panel>
        <Panel title="Настройки">
          <ProjectForm row={row} onSaved={async (body) => {
            await api(path, { method: "PATCH", body }); await project.refetch();
          }} />
          {!confirmDelete ? <Button onClick={() => setConfirmDelete(true)}>Удалить проект</Button> :
            <div className="actions"><Button disabled={action.busy} onClick={() => void action.run(async () => {
              await api(path, { method: "DELETE" }); navigate("/");
            })}>Подтвердить удаление</Button><Button onClick={() => setConfirmDelete(false)}>Отмена</Button></div>}
        </Panel>
      </div>
      <div className="stack">
        <Panel title="Документы">
          {docs.isPending && <Loading />}<Problem error={docs.error} />
          {docs.data?.items.length === 0 && <p className="muted">Документов пока нет.</p>}
          <ul className="rows">{docs.data?.items.map((doc) => <li key={doc.id}><Link to={`/documents/${doc.id}`}>{doc.title}</Link></li>)}</ul>
          <Pager offset={docOffset} total={docs.data?.total ?? 0} step={20} onChange={setDocOffset} />
          {tree.data?.status === "ready" ? <GenerateForm key={`${fileId}:${symbolId}`} path={path} tree={tree.data}
            file={file} symbol={chosenSymbol.data} onQueued={setGenJob} /> :
            <p className="muted">Генерация станет доступна после индексации.</p>}
          {genJob && <JobProgress key={genJob} id={genJob} onDone={generated} />}
        </Panel>
        {file && <Panel title={file.relative_path}>
          <p>{file.line_count} строк · {file.language}</p>
          {file.parse_status === "failed" && <p className="problem">Файл не удалось разобрать.</p>}
          {symbols.isPending && <Loading />}<Problem error={symbols.error} />
          {symbols.data?.items.length === 0 && <p>Нет объявлений.</p>}
          <ul className="rows">{symbols.data?.items.map((sym) => <li key={sym.id}>
            <Button onClick={() => setSymbol(sym.id)}>{sym.name}</Button><span className="muted">{sym.kind}</span>
          </li>)}</ul><Pager offset={symbolOffset} total={symbols.data?.total ?? 0} step={20} onChange={setSymbolOffset} />
        </Panel>}
        {symbolId && <SymbolDetails key={symbolId} id={symbolId} onSelect={setSymbol} />}
      </div>
    </div></>;
}
