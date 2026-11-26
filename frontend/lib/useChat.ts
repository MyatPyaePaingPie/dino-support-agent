"use client";

import { useCallback, useRef, useState } from "react";

export type Step = { step: string; detail: string };

export type ChatMessage = {
  id: number;
  role: "user" | "agent" | "system";
  text: string;
  steps?: Step[]; // agent turns only: the live pipeline steps, kept as a timeline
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
  thresholds: { answer: number; escalate: number };
  hits: RetrievalHit[];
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
  reason: string;
  cited: string[];
};

/** Everything the observability drawer shows about the latest turn. */
export type Turn = { question: string; retrieval: Retrieval | null; trace: Trace | null };

let nextId = 0;

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/**
 * SSE chat hook. POSTs to the FastAPI /chat endpoint and parses the
 * text/event-stream response line by line. Event contract: backend/app/main.py.
 *
 *  status    -> appended to the agent turn's step timeline
 *  token     -> appended to the agent reply
 *  retrieval -> drawer: retrieved chunks, scores, gate decision
 *  trace     -> drawer: latency, tokens, cost, model, outcome, citations
 *  error     -> shown as a system notice
 */
export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [status, setStatus] = useState<"idle" | "streaming">("idle");
  const [turn, setTurn] = useState<Turn | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const send = useCallback(async (text: string) => {
    // The agent message exists from the start so its step timeline can
    // fill in before the first answer token arrives.
    // Addressed by id, not array index: state updaters run later, and an
    // index captured now could point at the wrong message by then.
    const agentId = ++nextId;
    setMessages((prev) => [
      ...prev,
      { id: ++nextId, role: "user", text },
      { id: agentId, role: "agent", text: "", steps: [] },
    ]);
    const updateAgent = (fn: (m: ChatMessage) => ChatMessage) =>
      setMessages((prev) => prev.map((m) => (m.id === agentId ? fn(m) : m)));
    const notice = (msg: string) =>
      setMessages((prev) => [...prev, { id: ++nextId, role: "system", text: msg }]);

    setStatus("streaming");
    setTurn({ question: text, retrieval: null, trace: null });

    const controller = new AbortController();
    abortRef.current = controller;

    const handle = (event: any) => {
      switch (event.type) {
        case "status":
          if (event.step === "done") break; // the trace already marks the end
          updateAgent((m) => ({
            ...m,
            steps: [...(m.steps ?? []), { step: event.step, detail: event.detail }],
          }));
          break;
        case "token":
          updateAgent((m) => ({ ...m, text: m.text + event.text }));
          break;
        case "retrieval":
          setTurn((t) => (t ? { ...t, retrieval: event as Retrieval } : t));
          break;
        case "trace":
          setTurn((t) => (t ? { ...t, trace: event as Trace } : t));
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
        body: JSON.stringify({ message: text }),
        signal: controller.signal,
      });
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
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        notice("Could not reach the support service. Please try again in a moment.");
      }
    } finally {
      // Drop an agent bubble that never received any text (for example when
      // the backend was unreachable), so no empty bubble is left behind.
      setMessages((prev) =>
        prev.filter((m) => !(m.id === agentId && !m.text && !(m.steps ?? []).length)));
      setStatus("idle");
      abortRef.current = null;
    }
  }, []);

  const stop = useCallback(() => {
    abortRef.current?.abort();
  }, []);

  return { messages, status, turn, send, stop };
}
