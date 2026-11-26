"use client";

import { useCallback, useRef, useState } from "react";

export type ChatMessage = { role: "user" | "agent" | "system"; text: string };
export type Trace = { latency_ms: number; tokens: number; cost_usd: number } | null;

const API_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/**
 * SSE chat hook. POSTs to the FastAPI /chat endpoint and parses the
 * text/event-stream response line by line.
 *
 * Event types handled (see backend/app/main.py for the contract):
 *  status -> sets the live step label; token -> appends to the agent reply;
 *  tool   -> appends a tool-call line; trace -> fills the observability
 *  drawer; error -> surfaces the fallback message.
 *
 * TODO (Nov 30): interruption handling. Keep the AbortController in the
 * ref and expose a stop() that aborts the fetch mid-stream; the voice
 * toggle calls stop() when the user starts speaking over the agent.
 */
export function useChat() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [status, setStatus] = useState<"idle" | "streaming">("idle");
  const [step, setStep] = useState<string>("");
  const [trace, setTrace] = useState<Trace>(null);
  const abortRef = useRef<AbortController | null>(null);

  const send = useCallback(async (text: string) => {
    setMessages((prev) => [...prev, { role: "user", text }]);
    setStatus("streaming");
    setTrace(null);

    const controller = new AbortController();
    abortRef.current = controller;
    let agentText = "";
    const agentIndex = { current: -1 };

    try {
      const res = await fetch(`${API_URL}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text }),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        throw new Error(`Backend returned ${res.status}`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      const flush = (chunk: string) => {
        buffer += chunk;
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          if (!line.startsWith("data:")) continue;
          const event = JSON.parse(line.slice(5).trim());
          if (event.type === "status") {
            setStep(event.detail ?? event.step);
          } else if (event.type === "token") {
            agentText += event.text;
            setMessages((prev) => {
              const next = [...prev];
              if (agentIndex.current === -1) {
                next.push({ role: "agent", text: agentText });
                agentIndex.current = next.length - 1;
              } else {
                next[agentIndex.current] = { role: "agent", text: agentText };
              }
              return next;
            });
          } else if (event.type === "tool") {
            setMessages((prev) => [
              ...prev,
              {
                role: "system",
                text: `Tool: ${event.tool} — ${JSON.stringify(event.result)}`,
              },
            ]);
          } else if (event.type === "trace") {
            setTrace({
              latency_ms: event.latency_ms,
              tokens: event.tokens,
              cost_usd: event.cost_usd,
            });
          } else if (event.type === "error") {
            setMessages((prev) => [
              ...prev,
              { role: "system", text: `Fallback: ${event.message}` },
            ]);
          }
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
        setMessages((prev) => [
          ...prev,
          {
            role: "system",
            text: "Could not reach the backend. Is it running on port 8000?",
          },
        ]);
      }
    } finally {
      setStatus("idle");
      setStep("");
      abortRef.current = null;
    }
  }, []);

  const stop = useCallback(() => {
    abortRef.current?.abort();
  }, []);

  return { messages, status, step, trace, send, stop };
}
