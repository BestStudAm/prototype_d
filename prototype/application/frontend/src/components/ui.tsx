import { useRef, useState, type ButtonHTMLAttributes, type FormEvent, type ReactNode } from "react";

export function Button({ className = "", type = "button", ...props }: ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button type={type} className={`button ${className}`} {...props} />;
}

export function Problem({ error }: { error: unknown }) {
  return error ? <p className="problem" role="alert">{error instanceof Error ? error.message : "Операция не выполнена."}</p> : null;
}

export function Loading() { return <p role="status" className="muted">Загрузка…</p>; }

export function useAction() {
  const active = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  async function run(task: () => Promise<unknown>, event?: FormEvent) {
    event?.preventDefault();
    if (active.current) return;
    active.current = true;
    setBusy(true);
    setError(null);
    try { await task(); } catch (problem) { setError(problem); } finally { active.current = false; setBusy(false); }
  }
  return { busy, error, run };
}

export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return <section className="panel"><h2>{title}</h2>{children}</section>;
}
