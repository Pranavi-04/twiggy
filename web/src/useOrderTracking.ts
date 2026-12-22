import { useEffect, useState } from "react";
import { ApiError } from "./api";
import { getSse } from "./sse";

export interface StatusEvent {
  id: string;
  order_id: string;
  status: string;
  label: string;
  at: string;
}

const TERMINAL = new Set(["DELIVERED", "CANCELLED"]);
const MAX_RETRIES = 8;

/** Follow one order's status over GET /api/orders/{id}/events. The server replays what was
 *  missed after Last-Event-ID, so a dropped connection resumes without gaps or duplicates. */
export function useOrderTracking(orderId: string | null) {
  const [events, setEvents] = useState<StatusEvent[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!orderId) return;
    const abort = new AbortController();
    let lastId: string | null = null;
    let finished = false;
    setEvents([]);
    setError(null);

    (async () => {
      for (let attempt = 0; !finished && !abort.signal.aborted; attempt++) {
        try {
          for await (const ev of getSse(`/api/orders/${encodeURIComponent(orderId)}/events`, lastId, abort.signal)) {
            if (ev.event !== "status") continue;
            const d = ev.data as Omit<StatusEvent, "id">;
            if (ev.id) lastId = ev.id;
            attempt = 0; // a working stream resets the backoff
            setEvents((list) => (list.some((x) => x.id === ev.id) ? list : [...list, { ...d, id: ev.id ?? String(list.length) }]));
            if (TERMINAL.has(d.status)) finished = true;
          }
          if (finished) return; // the server closes the stream after the last status
        } catch (e) {
          if (abort.signal.aborted) return;
          if (e instanceof ApiError && e.status < 500) {
            setError(e.body.message); // 401/404 will not fix themselves
            return;
          }
        }
        if (attempt >= MAX_RETRIES) {
          setError("Live tracking lost its connection.");
          return;
        }
        await new Promise((r) => setTimeout(r, Math.min(1000 * 2 ** attempt, 15_000)));
      }
    })();

    return () => abort.abort();
  }, [orderId]);

  return { events, error, status: events.at(-1)?.status ?? null };
}
