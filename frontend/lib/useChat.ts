"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

export type Channel = "chat" | "voice";

export type Step = {
  id: string;                 // tool call id, or a generated id for status steps
  kind: "status" | "tool";
  detail: string;
  state: "running" | "ok" | "failed" | "info" | "warn";
};

export type ChatMessage = {
  id: number;
  role: "user" | "agent" | "system";
  text: string;
  channel?: Channel;          // user turns: typed or spoken
  steps?: Step[];             // agent turns: the timeline of what the agent did
};

export type RetrievalHit = {
  chunk_id: string;
  title: string;
  section: string;
  similarity: number;
  vector_rank: number | null;
  keyword_rank: number | null;
};

export type Retrieval = {
  decision: "answer" | "clarify" | "escalate";
  best_similarity: number;
  answer_status?: "answered" | "clarify" | "escalated";
  reason?: string;            // why the answer step declined or asked to clarify
  thresholds: { answer: number; escalate: number };
  hits: RetrievalHit[];
};

export type Span = {
  kind: "llm" | "tool";
  name: string;
  latency_ms: number;
  model?: string;
  tokens_in?: number;
  tokens_out?: number;
  cost_usd?: number;
  fell_back?: boolean;
  note?: string;
  ok?: boolean;
  attempts?: number;
  summary?: string;
};

export type Trace = {
  latency_ms: number;
  tokens: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  model: string | null;
  fell_back: boolean;
  fallback_reason: string;
  outcome: string;
  cited: string[];
  actions: { action: string; reference: string; amount_usd: number | null }[];
  tickets: string[];
  verified_customer_id: string | null;
  spans: Span[];
};

/** Everything the observability drawer shows about the latest turn. */
export type Turn = {
  question: string;
  retrieval: Retrieval | null;
  trace: Trace | null;
  ended?: "stopped" | "unreachable" | "limited";   // finished without a trace
  voice?: boolean;                     // a live-voice turn (trace built in the browser)
};

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const SESSION_KEY = "dino-support-session";
let nextId = 0;

/** Fallback voice (Web Speech path): read a reply aloud with the browser's own voice. */
function speak(text: string) {
  if (typeof window === "undefined" || !("speechSynthesis" in window) || !text.trim()) return;
  window.speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.lang = "en-US";
  window.speechSynthesis.speak(u);
}
const hush = () => {
  if (typeof window !== "undefined" && "speechSynthesis" in window) window.speechSynthesis.cancel();
};

/** What the live-voice hook (useVoice) needs from the chat: the same messages, session, and drawer. */
export type ChatBridge = {
  getSession: () => string | null;
  setSession: (id: string) => void;
  addMessage: (m: Omit<ChatMessage, "id">) => number;
  updateMessage: (id: number, fn: (m: ChatMessage) => ChatMessage) => void;
  setTurn: React.Dispatch<React.SetStateAction<Turn | null>>;
  setVerified: (id: string | null) => void;
  notice: (text: string) => void;
};

/**
 * SSE chat hook: one POST /chat per turn, events parsed line by line.
 * Event contract: backend/app/main.py.
 *
 * The session id is issued by the server (first "session" event) and kept
 * in sessionStorage, so the agent remembers verification and pending
 * actions across turns, page reloads, and chat/voice switches in this tab.
 */
export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [status, setStatus] = useState<"idle" | "streaming">("idle");
  const [turn, setTurn] = useState<Turn | null>(null);
  const [verified, setVerified] = useState<string | null>(null);
  const sessionRef = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  // Set by stop() so an abort from "New conversation" is not reported as a stop.
  const stoppedRef = useRef(false);

  // Restore the conversation after a reload: the server is the memory.
  useEffect(() => {
    const sid = sessionStorage.getItem(SESSION_KEY);
    sessionRef.current = sid;
    if (!sid) return;
    fetch(`${API_URL}/sessions/${sid}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((t) => {
        if (!t) return sessionStorage.removeItem(SESSION_KEY);
        setVerified(t.verified_customer_id);
        setMessages(t.messages.map((m: { role: string; channel: Channel; content: string }) => ({
          id: ++nextId, role: m.role === "user" ? "user" : "agent", text: m.content, channel: m.channel,
        })));
      })
      .catch(() => {});
  }, []);

  const send = useCallback(async (text: string, channel: Channel = "chat") => {
    // Addressed by id, not array index: state updaters run later, and an
    // index captured now could point at the wrong message by then.
    const agentId = ++nextId;
    setMessages((prev) => [
      ...prev,
      { id: ++nextId, role: "user", text, channel },
      { id: agentId, role: "agent", text: "", steps: [] },
    ]);
    const updateAgent = (fn: (m: ChatMessage) => ChatMessage) =>
      setMessages((prev) => prev.map((m) => (m.id === agentId ? fn(m) : m)));
    const addStep = (step: Step) =>
      updateAgent((m) => ({ ...m, steps: [...(m.steps ?? []), step] }));
    const notice = (msg: string) =>
      setMessages((prev) => [...prev, { id: ++nextId, role: "system", text: msg }]);

    hush();
    let reply = "";  // the answer text without the Sources line, for reading aloud
    setStatus("streaming");
    setTurn({ question: text, retrieval: null, trace: null });
    const controller = new AbortController();
    abortRef.current = controller;
    stoppedRef.current = false;

    const handle = (event: any) => {
      switch (event.type) {
        case "session":
          sessionRef.current = event.session_id;
          sessionStorage.setItem(SESSION_KEY, event.session_id);
          break;
        case "status":
          // "thinking" steps are noise next to the tool steps; keep the rest.
          if (event.step === "done" || event.step === "received" || event.step === "thinking") break;
          addStep({ id: `s${++nextId}`, kind: "status", detail: event.detail,
                    state: event.step === "fallback" ? "warn" : "info" });
          break;
        case "tool_start":
          addStep({ id: event.id, kind: "tool", detail: event.label, state: "running" });
          break;
        case "tool_end":
          updateAgent((m) => ({
            ...m,
            steps: (m.steps ?? []).map((s) =>
              s.id === event.id ? { ...s, detail: event.summary, state: event.ok ? "ok" : "failed" } : s),
          }));
          break;
        case "token":
          if (!event.text.startsWith("\n\nSources:")) reply += event.text;
          updateAgent((m) => ({ ...m, text: m.text + event.text }));
          break;
        case "retrieval":
          setTurn((t) => (t ? { ...t, retrieval: event as Retrieval } : t));
          break;
        case "trace":
          setTurn((t) => (t ? { ...t, trace: event as Trace } : t));
          setVerified(event.verified_customer_id ?? null);
          break;
        case "error":
          notice(event.message);
          break;
      }
    };

    try {
      const res = await fetch(`${API_URL}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, session_id: sessionRef.current, channel }),
        signal: controller.signal,
      });
      if (res.status === 429) {  // rate limit or budget: the server says why, show that
        const detail = await res.json().then((j) => j.detail).catch(() => null);
        notice(detail ?? "The assistant is busy right now. Please try again in a moment.");
        setTurn((t) => (t ? { ...t, ended: "limited" } : t));
        return;
      }
      if (!res.ok || !res.body) throw new Error(`Backend returned ${res.status}`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      const flush = (chunk: string) => {
        buffer += chunk;
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          if (line.startsWith("data:")) handle(JSON.parse(line.slice(5).trim()));
        }
      };
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        flush(decoder.decode(value, { stream: true }));
      }
      flush(decoder.decode());
      if (channel === "voice") speak(reply);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        notice("Could not reach the support service. Please try again in a moment.");
        setTurn((t) => (t && !t.trace ? { ...t, ended: "unreachable" } : t));
      } else if (stoppedRef.current) {
        setTurn((t) => (t && !t.trace ? { ...t, ended: "stopped" } : t));
        // The backend runs a turn as one transaction and rolls it back when the
        // client disconnects, so nothing from this turn was kept: say so, since
        // a step above may read "Done" for an action that was undone.
        updateAgent((m) => ({
          ...m,
          steps: (m.steps ?? []).map((s) => (s.state === "running" ? { ...s, state: "failed" } : s)),
        }));
        notice("Stopped. Nothing from this message was saved, including any action shown above, "
               + "and the agent won't remember it.");
      }
    } finally {
      // No empty agent bubble when nothing arrived (backend unreachable).
      setMessages((prev) =>
        prev.filter((m) => !(m.id === agentId && !m.text && !(m.steps ?? []).length)));
      setStatus("idle");
      abortRef.current = null;
    }
  }, []);

  const stop = useCallback(() => {
    hush();
    stoppedRef.current = true;
    abortRef.current?.abort();
  }, []);

  /** Forget the session: the next message starts a fresh, unverified one. */
  const reset = useCallback(() => {
    hush();
    abortRef.current?.abort();
    sessionStorage.removeItem(SESSION_KEY);
    sessionRef.current = null;
    setMessages([]);
    setTurn(null);
    setVerified(null);
  }, []);

  const bridge: ChatBridge = useMemo(() => ({
    getSession: () => sessionRef.current,
    setSession: (id: string) => {
      sessionRef.current = id;
      sessionStorage.setItem(SESSION_KEY, id);
    },
    addMessage: (m) => {
      const id = ++nextId;
      setMessages((prev) => [...prev, { ...m, id }]);
      return id;
    },
    updateMessage: (id, fn) => setMessages((prev) => prev.map((m) => (m.id === id ? fn(m) : m))),
    setTurn,
    setVerified,
    notice: (text: string) => setMessages((prev) => [...prev, { id: ++nextId, role: "system", text }]),
  }), []);

  return { messages, status, turn, verified, send, stop, reset, bridge };
}
