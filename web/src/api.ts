import type { ApiErrorBody } from "./types";

const TOKEN_KEY = "twiggy.token";

export const tokenStore = {
  get: (): string | null => localStorage.getItem(TOKEN_KEY),
  set: (t: string) => localStorage.setItem(TOKEN_KEY, t),
  clear: () => localStorage.removeItem(TOKEN_KEY),
};

/** Any 401 sends the app back to the login screen. */
let onUnauthorized: () => void = () => {};
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn;
}
export function notifyUnauthorized() {
  if (tokenStore.get()) onUnauthorized();
}

export class ApiError extends Error {
  readonly status: number;
  readonly body: ApiErrorBody;
  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.status = status;
    this.body = body;
  }
}

async function errorFrom(r: Response): Promise<ApiError> {
  let body: ApiErrorBody = { code: "HTTP_ERROR", message: `Request failed (${r.status}).` };
  try {
    const json = await r.json();
    if (json && typeof json === "object" && "error" in json) body = json.error as ApiErrorBody;
  } catch {
    /* not JSON */
  }
  return new ApiError(r.status, body);
}

export function authHeaders(): Record<string, string> {
  const t = tokenStore.get();
  return t ? { Authorization: `Bearer ${t}` } : {};
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { ...authHeaders(), ...(init.headers as Record<string, string>) };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  const r = await fetch(path, { ...init, headers });
  if (r.status === 401) {
    const err = await errorFrom(r);
    notifyUnauthorized();
    throw err;
  }
  if (!r.ok) throw await errorFrom(r);
  if (r.status === 204) return undefined as T;
  return (await r.json()) as T;
}

export const get = <T,>(path: string) => api<T>(path);
export const post = <T,>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: JSON.stringify(body ?? {}) });
export const put = <T,>(path: string, body: unknown) =>
  api<T>(path, { method: "PUT", body: JSON.stringify(body) });
export const patch = <T,>(path: string, body: unknown) =>
  api<T>(path, { method: "PATCH", body: JSON.stringify(body) });
export const del = <T,>(path: string) => api<T>(path, { method: "DELETE" });

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) {
    const details = e.body.details;
    if (e.body.code === "VALIDATION_ERROR" && Array.isArray(details)) {
      return details
        .map((d: { field?: string; message?: string }) => `${d.field}: ${d.message}`)
        .join("; ");
    }
    return e.body.message;
  }
  return e instanceof Error ? e.message : String(e);
}
