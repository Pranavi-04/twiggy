import { useCallback, useRef, useState } from "react";
import { ApiError } from "./api";
import { postSse } from "./sse";
import type { ApiErrorBody, Cart, ChatMessage, Confirmation, Order, RepeatOption, TraceItem } from "./types";

let nextId = 0;
const newId = () => `m${++nextId}`;

/** One Genie chat: sends messages, turns the event stream into chat state. */
export function useGenie(onCart: (cart: Cart) => void) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);
  const abort = useRef<AbortController | null>(null);

  const send = useCallback(
    async (text: string) => {
      const message = text.trim();
      if (!message || busy) return;
      const assistantId = newId();
      setMessages((m) => [
        ...m,
        { id: newId(), role: "user", text: message, trace: [] },
        { id: assistantId, role: "assistant", text: "", trace: [], streaming: true },
      ]);
      setConfirmation(null); // any reply answers (or replaces) the pending confirmation
      setBusy(true);
      const update = (fn: (msg: ChatMessage) => ChatMessage) =>
        setMessages((m) => m.map((x) => (x.id === assistantId ? fn(x) : x)));
      const addTrace = (item: TraceItem) => update((x) => ({ ...x, trace: [...x.trace, item] }));

      abort.current = new AbortController();
      try {
        const body = threadId ? { message, thread_id: threadId } : { message };
        for await (const { event, data } of postSse("/api/genie/chat", body, abort.current.signal)) {
          const d = data as Record<string, unknown>;
          switch (event) {
            case "token":
              update((x) => ({ ...x, text: x.text + String(d.text ?? "") }));
              break;
            case "tool_call":
              addTrace({
                kind: "call",
                name: String(d.name),
                arguments: (d.arguments as Record<string, unknown>) ?? {},
                blocked: Boolean(d.blocked),
                injected: (d.injected as string[]) ?? [],
              });
              break;
            case "tool_result":
              addTrace({ kind: "result", name: String(d.name), ok: Boolean(d.ok), summary: String(d.summary ?? "") });
              break;
            case "cart_updated":
              onCart(d.cart as Cart);
              break;
            case "confirmation_required": {
              const c = d as unknown as Confirmation;
              setConfirmation(c);
              update((x) => ({ ...x, confirmation: c }));
              break;
            }
            case "repeat_options":
              update((x) => ({ ...x, repeatOptions: (d.options as RepeatOption[]) ?? [] }));
              break;
            case "order_placed": {
              const o = d.order as Order;
              setOrders((list) => [o, ...list.filter((x) => x.order_id !== o.order_id)]);
              setConfirmation(null);
              update((x) => ({ ...x, order: o }));
              break;
            }
            case "error":
              update((x) => ({ ...x, error: d as unknown as ApiErrorBody }));
              break;
            case "done":
              if (typeof d.thread_id === "string") setThreadId(d.thread_id);
              if (!d.awaiting_reply) setConfirmation(null);
              break;
          }
        }
      } catch (e) {
        if (!(e instanceof DOMException && e.name === "AbortError")) {
          const err: ApiErrorBody =
            e instanceof ApiError ? e.body : { code: "NETWORK", message: "Could not reach Twiggy. Check your connection." };
          update((x) => ({ ...x, error: err }));
        }
      } finally {
        update((x) => ({ ...x, streaming: false }));
        setBusy(false);
        abort.current = null;
      }
    },
    [busy, threadId, onCart],
  );

  const newChat = useCallback(() => {
    abort.current?.abort();
    setMessages([]);
    setThreadId(null);
    setConfirmation(null);
  }, []);

  /** The cart changed outside the chat (e.g. restored): a pending preview no longer matches. */
  const dismissConfirmation = useCallback(() => setConfirmation(null), []);

  return { messages, threadId, busy, confirmation, orders, setOrders, send, newChat, dismissConfirmation };
}
