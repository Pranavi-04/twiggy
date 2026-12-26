import { ApiError, authHeaders, notifyUnauthorized } from "./api";

export interface SseEvent {
  event: string;
  data: unknown;
  id?: string;
}

/** POST a JSON body and yield Server-Sent Events from the response.
 *  EventSource cannot POST or send an Authorization header, so the stream is parsed here. */
export function postSse(path: string, body: unknown, signal?: AbortSignal): AsyncGenerator<SseEvent> {
  return streamSse(path, {
    method: "POST",
    headers: { ...authHeaders(), "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });
}

/** GET an event stream with the bearer token; pass the last seen id to resume after it. */
export function getSse(path: string, lastEventId?: string | null, signal?: AbortSignal): AsyncGenerator<SseEvent> {
  const headers: Record<string, string> = { ...authHeaders(), Accept: "text/event-stream" };
  if (lastEventId) headers["Last-Event-ID"] = lastEventId;
  return streamSse(path, { method: "GET", headers, signal });
}

/** The server pings every 15 s, so this much silence means the connection is dead (e.g. the
 *  server restarted) even though the browser has not noticed. */
const SILENCE_MS = 45_000;

async function readOrFail<T>(read: Promise<T>): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const silence = new Promise<never>((_, reject) => {
    timer = setTimeout(
      () => reject(new ApiError(504, { code: "NETWORK", message: "Lost the connection to Twiggy. Please try again." })),
      SILENCE_MS,
    );
  });
  try {
    return await Promise.race([read, silence]);
  } finally {
    clearTimeout(timer);
  }
}

async function* streamSse(path: string, init: RequestInit): AsyncGenerator<SseEvent> {
  const r = await fetch(path, init);
  if (r.status === 401) notifyUnauthorized();
  if (!r.ok || !r.body) {
    let err = { code: "HTTP_ERROR", message: `Request failed (${r.status}).` };
    try {
      const json = await r.json();
      if (json?.error) err = json.error;
    } catch {
      /* not JSON */
    }
    throw new ApiError(r.status, err);
  }

  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await readOrFail(reader.read());
    if (done) break;
    buffer += value;
    // Events end with a blank line; sse-starlette uses \r\n line endings.
    const parts = buffer.split(/\r\n\r\n|\n\n|\r\r/);
    buffer = parts.pop() ?? "";
    for (const raw of parts) {
      const ev = parseEvent(raw);
      if (ev) yield ev;
    }
  }
  const tail = parseEvent(buffer);
  if (tail) yield tail;
}

function parseEvent(raw: string): SseEvent | null {
  let event = "message";
  let id: string | undefined;
  const data: string[] = [];
  for (const line of raw.split(/\r\n|\n|\r/)) {
    if (!line || line.startsWith(":")) continue; // comments are keep-alive pings
    const i = line.indexOf(":");
    const field = i === -1 ? line : line.slice(0, i);
    const value = i === -1 ? "" : line.slice(i + 1).replace(/^ /, "");
    if (field === "event") event = value;
    else if (field === "data") data.push(value);
    else if (field === "id") id = value;
  }
  if (!data.length) return null;
  const text = data.join("\n");
  try {
    return { event, data: JSON.parse(text), id };
  } catch {
    return { event, data: text, id };
  }
}
