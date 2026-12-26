import { useQuery } from "@tanstack/react-query";
import type { FormEvent } from "react";
import { api, type Prompt } from "../api/client";
import { Button, Loading, Panel, Problem, useAction } from "../components/ui";

function usePrompts() {
  return useQuery({ queryKey: ["prompts"], queryFn: ({ signal }) => api<Prompt[]>("/prompts", { signal }) });
}

export function PromptSelect({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const prompts = usePrompts();
  return <><label>Промпт<select value={value} onChange={(e) => onChange(e.target.value)}>
    <option value="">Без промпта</option>
    {prompts.data?.map((row) => <option key={row.id} value={row.id}>{row.slot}. {row.title}</option>)}
  </select></label><Problem error={prompts.error} /></>;
}

function PromptForm({ row, onSaved }: { row?: Prompt; onSaved: () => void }) {
  const action = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    const form = e.currentTarget;
    const data = new FormData(form);
    void action.run(async () => {
      await api(row ? `/prompts/${row.id}` : "/prompts", {
        method: row ? "PATCH" : "POST", body: { title: data.get("title"), content: data.get("content") },
      });
      if (!row) form.reset();
      onSaved();
    }, e);
  }
  return <form className="stack prompt-form" onSubmit={submit}>
    <h3>{row ? `Слот ${row.slot}` : "Новый промпт"}</h3>
    <label>Название<input name="title" defaultValue={row?.title} maxLength={160} required /></label>
    <label>Текст промпта<textarea name="content" defaultValue={row?.content} rows={3} maxLength={2000} required /></label>
    <div className="actions"><Button type="submit" className="primary" disabled={action.busy}>{row ? "Сохранить промпт" : "Добавить промпт"}</Button>
      {row && <Button disabled={action.busy} onClick={() => void action.run(async () => {
        await api(`/prompts/${row.id}`, { method: "DELETE" }); onSaved();
      })}>Удалить промпт</Button>}</div>
    <Problem error={action.error} />
  </form>;
}

export function PromptsPage() {
  const prompts = usePrompts();
  return <Panel title="Мои промпты">
    <p className="muted">Три личных слота. Для каждой операции можно выбрать один шаблон или не выбирать ни одного.</p>
    {prompts.isPending && <Loading />}<Problem error={prompts.error} />
    {prompts.data && <div className="cards">
      {prompts.data.map((row) => <PromptForm key={row.id} row={row} onSaved={() => void prompts.refetch()} />)}
      {prompts.data.length < 3 && <PromptForm onSaved={() => void prompts.refetch()} />}
    </div>}
  </Panel>;
}
