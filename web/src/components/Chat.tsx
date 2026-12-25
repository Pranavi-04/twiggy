import { useEffect, useRef, useState, type FormEvent, type RefObject } from "react";
import { get } from "../api";
import type { ChatMessage, Confirmation, RepeatOption, Suggestions, TraceItem } from "../types";
import { ConfirmCard } from "./CartPanel";
import { useMic } from "../useVoice";
import { OrderStatusCards } from "./OrderStatusCards";
import { Button, Chip } from "./ui";

const EXAMPLES = [
  "Something spicy under ₹300 that arrives in 30 minutes, no peanuts",
  "Paneer biryani for two",
  "A light Jain lunch",
];

const SUGGESTION_CLASS =
  "rounded-lg bg-white px-3 py-2 text-left text-sm text-stone-700 ring-1 ring-stone-200 hover:bg-stone-50";

/** The empty chat: dishes for the time of day and the weather, or fixed examples when there
 *  are none (or the call fails). Mounted per empty chat, so each new chat loads fresh ones. */
function Welcome({ onSend }: { onSend: (text: string) => void }) {
  const [suggestions, setSuggestions] = useState<Suggestions | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let live = true;
    get<Suggestions>("/api/suggestions")
      .then((s) => live && setSuggestions(s))
      .catch(() => {})
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, []);
  return (
    <div className="mx-auto max-w-md space-y-4 pt-10 text-center">
      {suggestions && <p className="text-sm font-medium text-brand-700">{suggestions.headline}</p>}
      <p className="text-lg font-medium text-stone-800">What would you like to eat?</p>
      <p className="text-sm text-stone-500">
        Genie suggests dishes with a preview. Confirm to order, or add them to your cart for later. Nothing is
        ordered until you confirm.
      </p>
      {!loading && (
        <div className="flex flex-col gap-2" data-testid="suggestions">
          {suggestions?.dishes.length
            ? suggestions.dishes.map((d) => (
                <button key={d.dish_id} type="button" onClick={() => onSend(d.message)} className={SUGGESTION_CLASS}>
                  <span className="flex justify-between gap-3">
                    <span className="font-medium text-stone-900">{d.name}</span>
                    <span className="tabular-nums">{d.price_display}</span>
                  </span>
                  <span className="text-xs text-stone-500">{d.restaurant_name}</span>
                </button>
              ))
            : EXAMPLES.map((ex) => (
                <button key={ex} type="button" onClick={() => onSend(ex)} className={SUGGESTION_CLASS}>
                  {ex}
                </button>
              ))}
        </div>
      )}
    </div>
  );
}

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

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "2026-12-22" -> "22 Dec", as in Genie's text. */
function shortDate(iso: string): string {
  const [, m, d] = iso.slice(0, 10).split("-").map(Number);
  return m >= 1 && m <= 12 && d ? `${d} ${MONTHS[m - 1]}` : iso;
}

function RepeatCards({ options, disabled, onPick }: { options: RepeatOption[]; disabled: boolean; onPick: (n: number) => void }) {
  return (
    <ul className="space-y-2" data-testid="repeat-options" aria-label="Past orders to repeat">
      {options.slice(0, 3).map((o) => (
        <li key={o.index} className="flex items-start justify-between gap-3 rounded-xl bg-brand-50 p-3 ring-1 ring-brand-100">
          <div className="min-w-0 space-y-1">
            <p className="text-sm font-semibold text-stone-900">
              {o.index}. {o.restaurant_name}
            </p>
            <p className="text-xs text-stone-600">{o.dishes.map((d) => `${d.quantity} × ${d.name}`).join(", ")}</p>
            <div className="flex flex-wrap items-center gap-2 text-xs text-stone-500">
              <span className="font-medium text-stone-800 tabular-nums">₹{o.total}</span>
              <Chip>
                {o.times_ordered === 1 ? "ordered once" : `ordered ${o.times_ordered} times`} ·{" "}
                {o.times_ordered === 1 ? "" : "last "}
                {shortDate(o.last_ordered)}
              </Chip>
            </div>
          </div>
          <Button variant="secondary" className="shrink-0" disabled={disabled} onClick={() => onPick(o.index)} data-testid={`repeat-${o.index}`}>
            Repeat
          </Button>
        </li>
      ))}
    </ul>
  );
}

function Bubble({
  m,
  pending,
  busy,
  isLast,
  onConfirm,
  onChange,
  onSend,
}: {
  m: ChatMessage;
  pending: Confirmation | null;
  busy: boolean;
  isLast: boolean;
  onConfirm: () => void;
  onChange: () => void;
  onSend: (text: string) => void;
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
        {isLast && !!m.repeatOptions?.length && (
          <RepeatCards options={m.repeatOptions} disabled={busy} onPick={(n) => onSend(String(n))} />
        )}
        {live && (
          <ConfirmCard
            c={m.confirmation!}
            onConfirm={onConfirm}
            onAddToCart={() => onSend("add to cart")}
            onChange={onChange}
            disabled={busy}
            compact
          />
        )}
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

  // Speech never confirms an order: while Genie waits for a yes (or a failed turn leaves that
  // unclear), the words only fill the box and the user taps Send or Confirm.
  const last = messages[messages.length - 1];
  const holdSpeech = Boolean(pending || last?.error);
  const [heard, setHeard] = useState(false);
  const mic = useMic({
    onText: setInput,
    onDone: (text) => {
      if (holdSpeech || busy) {
        setHeard(true);
        inputRef.current?.focus();
      } else {
        onSend(text);
        setInput("");
      }
    },
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!input.trim() || busy) return;
    mic.cancel();
    setHeard(false);
    onSend(input);
    setInput("");
  }

  return (
    <section className="flex h-full flex-col" aria-label="Chat with Genie">
      <div className="flex-1 space-y-4 overflow-y-auto p-4" aria-live="polite">
        {messages.length === 0 && <Welcome onSend={onSend} />}
        {messages.map((m, i) => (
          <Bubble
            key={m.id}
            m={m}
            pending={pending}
            busy={busy}
            isLast={i === messages.length - 1}
            onConfirm={onConfirm}
            onChange={onChange}
            onSend={onSend}
          />
        ))}
        <div ref={end} />
      </div>
      {(mic.error || (heard && input && holdSpeech)) && (
        <p role="status" className="border-t border-stone-200 bg-white px-3 pt-2 text-xs text-stone-600" data-testid="voice-note">
          {mic.error ?? "Check what I heard, then tap Send."}
        </p>
      )}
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
          placeholder={mic.listening ? "Listening…" : pending ? 'Reply "yes" to order, or ask for a change…' : "e.g. something spicy under ₹300"}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) submit(e);
          }}
        />
        {mic.supported && (
          <Button
            variant="secondary"
            className={mic.listening ? "animate-pulse ring-2 ring-red-500" : ""}
            onClick={() => {
              setHeard(false);
              mic.toggle();
            }}
            disabled={busy}
            aria-pressed={mic.listening}
            aria-label={mic.listening ? "Stop listening" : "Speak"}
            title="Speak in English or Hinglish. Your browser may send the audio to its own speech service."
            data-testid="mic-button"
          >
            <span aria-hidden>🎤</span>
          </Button>
        )}
        <Button type="submit" disabled={busy || !input.trim()} data-testid="send-button">
          {busy ? "…" : "Send"}
        </Button>
      </form>
    </section>
  );
}
