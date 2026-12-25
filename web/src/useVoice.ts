import { useCallback, useEffect, useRef, useState } from "react";
import type { ChatMessage } from "./types";

/* Voice through the browser's own Web Speech API: nothing goes through Twiggy's server.
   TypeScript's DOM types do not include speech recognition, so the parts used are typed here. */

interface RecognitionResultEvent {
  results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }>;
}
interface Recognition {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((e: RecognitionResultEvent) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}
type RecognitionClass = new () => Recognition;

const LANG = "en-IN"; // understands Indian English and gives Hinglish in English letters

function recognitionClass(): RecognitionClass | undefined {
  const w = window as unknown as { SpeechRecognition?: RecognitionClass; webkitSpeechRecognition?: RecognitionClass };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition;
}

const ERRORS: Record<string, string> = {
  "not-allowed": "The microphone is blocked. Allow it for this site in your browser settings, or type instead.",
  "service-not-allowed": "Your browser does not allow speech recognition here. Please type instead.",
  "audio-capture": "No microphone was found.",
  "no-speech": "I didn't hear anything. Tap the mic and try again.",
  network: "Speech recognition could not reach its service. Please type instead.",
};

/** Speech to text. onText gets the words so far; onDone gets the finished sentence. */
export function useMic({ onText, onDone }: { onText: (text: string) => void; onDone: (text: string) => void }) {
  const [listening, setListening] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const active = useRef<Recognition | null>(null);
  const handlers = useRef({ onText, onDone });
  useEffect(() => {
    handlers.current = { onText, onDone };
  });

  /** Drop what is being said (nothing is sent). */
  const cancel = useCallback(() => {
    const r = active.current;
    active.current = null;
    setListening(false);
    r?.abort();
  }, []);
  useEffect(() => cancel, [cancel]);

  const toggle = useCallback(() => {
    if (active.current) return active.current.stop(); // finish: what was said so far counts
    const Recognizer = recognitionClass();
    if (!Recognizer) return;
    window.speechSynthesis?.cancel(); // or Genie would hear itself
    const r = new Recognizer();
    r.lang = LANG;
    r.interimResults = true;
    r.continuous = false;
    let text = "";
    let failed = false;
    r.onresult = (e) => {
      if (active.current !== r) return;
      text = Array.from(e.results, (x) => x[0].transcript).join(" ").replace(/\s+/g, " ").trim();
      handlers.current.onText(text);
    };
    r.onerror = (e) => {
      if (active.current !== r || e.error === "aborted") return;
      failed = true;
      setError(ERRORS[e.error] ?? "Speech recognition failed. Please type instead.");
    };
    r.onend = () => {
      if (active.current !== r) return;
      active.current = null;
      setListening(false);
      if (text && !failed) handlers.current.onDone(text);
    };
    active.current = r;
    setError(null);
    try {
      r.start();
      setListening(true);
    } catch {
      active.current = null;
      setError("Speech recognition could not start. Please type instead.");
    }
  }, []);

  return { supported: Boolean(recognitionClass()), listening, error, toggle, cancel };
}

/** Genie's text as short sentences to say: "₹1,250" -> "1250 rupees", no bullets or order ids. */
export function speakable(text: string): string[] {
  return text
    .replace(/₹\s?([\d,]+(?:\.\d+)?)/g, (_, n: string) => `${n.replace(/,/g, "")} rupees`)
    .replace(/\bord_\w+\s*/g, "")
    .replace(/[•*_]/g, " ")
    .replace(/(\d)\s*×\s*/g, "$1 ")
    .split(/\n+|(?<=[.!?])\s+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

const READ_KEY = "twiggy.readAloud";

/** Reads each reply once it is complete, when switched on. The choice is remembered. */
export function useReadAloud(messages: ChatMessage[]) {
  const supported = "speechSynthesis" in window;
  const [on, setOn] = useState(() => supported && localStorage.getItem(READ_KEY) === "1");
  const streamingId = useRef<string | null>(null);

  const stop = useCallback(() => {
    if (supported) window.speechSynthesis.cancel();
  }, [supported]);
  useEffect(() => stop, [stop]);

  const last = messages[messages.length - 1];
  useEffect(() => {
    if (!last || last.role !== "assistant") return;
    if (last.streaming) {
      if (streamingId.current !== last.id) stop(); // a new turn: stop reading the previous reply
      streamingId.current = last.id;
      return;
    }
    if (streamingId.current !== last.id) return;
    streamingId.current = null; // finished just now: read it, once
    if (!on) return;
    for (const sentence of speakable(last.text || last.error?.message || "")) {
      // One utterance per sentence: some browsers cut long ones off.
      const u = new SpeechSynthesisUtterance(sentence);
      u.lang = LANG;
      window.speechSynthesis.speak(u);
    }
  }, [last, on, stop]);

  const toggle = useCallback(() => {
    if (on) stop();
    localStorage.setItem(READ_KEY, on ? "0" : "1");
    setOn(!on);
  }, [on, stop]);

  return { supported, on, toggle, stop };
}
