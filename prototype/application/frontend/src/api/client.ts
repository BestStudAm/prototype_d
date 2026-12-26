import type { components } from "./schema";

type Schema = components["schemas"];
export type User = Schema["UserPublic"];
export type Project = Schema["ProjectPublic"];
export type Tree = Schema["SnapshotTree"];
export type SourceFile = Schema["FileEntry"];
export type Symbol = Schema["SymbolView"];
export type Job = Schema["JobPublic"];
export type Accepted = Schema["JobAccepted"];
export type Document = Schema["DocumentDetail"];
export type DocumentItem = Schema["DocumentView"];
export type Version = Schema["VersionView"];
export type History = Schema["HistoryItem"];
export type Proposal = Schema["ProposalView"];
export type Prompt = Schema["PromptView"];
export type Generate = Schema["GenerateRequest"];
export type Page<T> = { items: T[]; total: number };
export type Citation = {
  chunk_id: string; section_key: string; path: string; start_line: number;
  end_line: number; commit_sha: string; url: string | null;
};
export type Fragment = { path: string; start_line: number; end_line: number; text: string };
export type Relation = { id: string; kind: string; line: number; confidence: string };

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) { super(message); }
}

let csrf: string | null = null;
export function clearSession() { csrf = null; }
type Options = { method?: string; body?: unknown; signal?: AbortSignal; key?: string; auth?: boolean };

async function request(path: string, { method = "GET", body, signal, key, auth = true }: Options = {}) {
  const headers = new Headers();
  if (body !== undefined) headers.set("Content-Type", "application/json");
  if (csrf && method !== "GET") headers.set("X-CSRF-Token", csrf);
  if (key) headers.set("Idempotency-Key", key);
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method, headers, signal, credentials: "same-origin", body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError(0, "offline", "Не удалось связаться с сервером.");
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    if (auth && response.status === 401 && csrf) {
      clearSession();
      window.dispatchEvent(new Event("codeatlas:expired"));
    }
    throw new ApiError(response.status, data.code ?? "request_failed", data.message ?? `Ошибка HTTP ${response.status}`);
  }
  const token = response.headers.get("X-CSRF-Token");
  if (token) csrf = token;
  return response;
}

export async function api<T>(path: string, options?: Options): Promise<T> {
  const response = await request(path, options);
  return response.status === 204 ? undefined as T : response.json() as Promise<T>;
}

export function queued<T = Accepted>(path: string, body?: unknown) {
  return api<T>(path, { method: "POST", body, key: crypto.randomUUID() });
}

export async function download(path: string, title: string) {
  const response = await request(path);
  const url = URL.createObjectURL(await response.blob());
  const link = window.document.createElement("a");
  link.href = url;
  link.download = `${title.replace(/[<>:"/\\|?*\x00-\x1f]/g, "_") || "document"}.md`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
