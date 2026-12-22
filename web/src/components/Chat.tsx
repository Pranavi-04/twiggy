import { useEffect, useRef, type FormEvent, type RefObject } from "react";
import type { ChatMessage, Confirmation, TraceItem } from "../types";
import { ConfirmCard } from "./CartPanel";
import { OrderStatusCards } from "./OrderStatusCards";
import { Button, Chip } from "./ui";

const EXAMPLES = [
  "Something spicy under ₹300 that arrives in 30 minutes, no peanuts",
  "Paneer biryani for two",
  "A light Jain lunch",
];

function argText(v: unknown): string {
  if (Array.isArray(v)) return v.join(", ");
  if (v && typeof v === "object") return JSON.stringify(v);
  return String(v);
}

function TraceRow({ t }: { t: TraceItem }) {
  if (t.kind === "result") {
    return (
      <li className="flex gap-2 pl-5 text-stone-600">
        <span aria-hidden>{t.ok ? "✓" : "✗"}</span>
        <span className={t.ok ? "" : "text-red-700"}>{t.summary}</span>
      </li>
    );
  }
  const args = Object.entries(t.arguments ?? {}).filter(([, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length));
  return (
    <li className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono font-medium text-stone-800">{t.name}</span>
        {t.blocked && <Chip tone="red">blocked: not allowed for the model</Chip>}
        {!!t.injected?.length && <Chip tone="brand">added by Genie: {t.injected.join(", ")}</Chip>}
      </div>
      {args.length > 0 && (
        <div className="flex flex-wrap gap-1 pl-5">
          {args.map(([k, v]) => (
            <span
              key={k}
              className={`rounded px-1.5 py-0.5 font-mono text-[11px] ${t.injected?.includes(k) ? "bg-brand-100 text-brand-700" : "bg-stone-100 text-stone-600"}`}
            >
              {k}={argText(v)}
            </span>
          ))}
        </div>
      )}
    </li>
  );
}

function Trace({ trace }: { trace: TraceItem[] }) {
  if (!trace.length) return null;
  const calls = trace.filter((t) => t.kind === "call").length;
  return (
    <details className="group mt-2 text-xs" data-testid="tool-trace">
      <summary className="cursor-pointer select-none text-stone-500 hover:text-stone-700">
        {calls} tool call{calls === 1 ? "" : "s"}
      </summary>
      <ol className="mt-2 space-y-2 rounded-lg bg-stone-50 p-3 ring-1 ring-stone-200">
        {trace.map((t, i) => (
          <TraceRow key={i} t={t} />
        ))}
      </ol>
    </details>
  );
}

function Bubble({
  m,
  pending,
  busy,
  onConfirm,
  onChange,
}: {
  m: ChatMessage;
  pending: Confirmation | null;
  busy: boolean;
  onConfirm: () => void;
  onChange: () => void;
}) {
  if (m.role === "user") {
    return (
      <div className="flex justify-end">
        <p className="max-w-[80%] rounded-2xl rounded-br-sm bg-brand-600 px-4 py-2 text-sm whitespace-pre-wrap text-white">{m.text}</p>
      </div>
    );
  }
  const live = m.confirmation && pending && m.confirmation === pending;
  return (
    <div className="flex justify-start" data-testid="assistant-message">
      <div className="max-w-[85%] space-y-2 rounded-2xl rounded-bl-sm bg-white px-4 py-3 text-sm text-stone-800 ring-1 ring-stone-200">
        {m.text ? (
          <p className="whitespace-pre-wrap">{m.text}</p>
        ) : m.streaming ? (
          <p className="animate-pulse text-stone-400">Genie is thinking…</p>
        ) : null}
        {m.error && (
          <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-red-700 ring-1 ring-red-200">
            {m.error.message}
            {m.error.code === "LLM_UNAVAILABLE" && " (Genie's AI model is busy or unreachable; your cart is unchanged.)"}
          </p>
        )}
        {live && <ConfirmCard c={m.confirmation!} onConfirm={onConfirm} onChange={onChange} disabled={busy} compact />}
        {m.order && (
          <>
            <p className="rounded-lg bg-green-50 px-3 py-2 text-green-800 ring-1 ring-green-200">
              Order <span className="font-mono">{m.order.order_id}</span> placed. Live updates follow here.
            </p>
            <OrderStatusCards orderId={m.order.order_id} />
          </>
        )}
        <Trace trace={m.trace} />
      </div>
    </div>
  );
}

export function Chat({
  messages,
  busy,
  pending,
  input,
  setInput,
  inputRef,
  onSend,
  onConfirm,
  onChange,
}: {
  messages: ChatMessage[];
  busy: boolean;
  pending: Confirmation | null;
  input: string;
  setInput: (v: string) => void;
  inputRef: RefObject<HTMLTextAreaElement | null>;
  onSend: (text: string) => void;
  onConfirm: () => void;
  onChange: () => void;
}) {
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // Block body on purpose: newer browsers return a Promise from smooth scrollIntoView, and an
    // effect may only return a cleanup function.
    end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!input.trim() || busy) return;
    onSend(input);
    setInput("");
  }

  return (
    <section className="flex h-full flex-col" aria-label="Chat with Genie">
      <div className="flex-1 space-y-4 overflow-y-auto p-4" aria-live="polite">
        {messages.length === 0 && (
          <div className="mx-auto max-w-md space-y-4 pt-10 text-center">
            <p className="text-lg font-medium text-stone-800">What would you like to eat?</p>
            <p className="text-sm text-stone-500">
              Genie searches, fills your cart and shows you a preview. Nothing is ordered until you confirm.
            </p>
            <div className="flex flex-col gap-2">
              {EXAMPLES.map((ex) => (
                <button
                  key={ex}
                  type="button"
                  onClick={() => onSend(ex)}
                  className="rounded-lg bg-white px-3 py-2 text-left text-sm text-stone-700 ring-1 ring-stone-200 hover:bg-stone-50"
                >
                  {ex}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <Bubble key={m.id} m={m} pending={pending} busy={busy} onConfirm={onConfirm} onChange={onChange} />
        ))}
        <div ref={end} />
      </div>
      <form onSubmit={submit} className="flex items-end gap-2 border-t border-stone-200 bg-white p-3">
        <label htmlFor="chat-input" className="sr-only">
          Message Genie
        </label>
        <textarea
          id="chat-input"
          ref={inputRef}
          data-testid="chat-input"
          rows={1}
          className="max-h-32 min-h-10 flex-1 resize-none rounded-lg border border-stone-300 px-3 py-2 text-sm focus:border-brand-500 focus:ring-2 focus:ring-brand-500/20 focus:outline-none"
          placeholder={pending ? 'Reply "yes" to order, or ask for a change…' : "e.g. something spicy under ₹300"}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) submit(e);
          }}
        />
        <Button type="submit" disabled={busy || !input.trim()} data-testid="send-button">
          {busy ? "…" : "Send"}
        </Button>
      </form>
    </section>
  );
}
