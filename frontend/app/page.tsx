"use client";

import { useState } from "react";
import { useChat } from "../lib/useChat";
import VoiceToggle from "../components/VoiceToggle";
import ObservabilityDrawer from "../components/ObservabilityDrawer";

export default function ChatPage() {
  const { messages, status, turn, send } = useChat();
  const [input, setInput] = useState("");

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim()) return;
    send(input.trim());
    setInput("");
  };

  return (
    <main className="container">
      <h1>Dino Deliveries Support</h1>
      <p className="subtitle">
        Streaming chat grounded in Dino Deliveries support policies. Voice input is an early preview.
      </p>

      <div className="toolbar">
        <VoiceToggle
          onTranscript={(text) => send(text)}
          disabled={status === "streaming"}
        />
        <span className="status">
          {status === "streaming" ? "Agent is responding…" : "Idle"}
        </span>
      </div>

      <div className="chat">
        {messages.length === 0 && (
          <div className="msg system">
            Ask about deliveries, late hatchlings, egg claims, tiers, or
            contracts. Try: &ldquo;My hatchling arrived late. Can I get a
            refund?&rdquo;
          </div>
        )}
        {messages.map((m) => (
          <div key={m.id} className={`msg ${m.role}`}>
            {m.steps && m.steps.length > 0 && (
              <ol className="steps">
                {m.steps.map((s, j) => (
                  <li key={j} className={`step-${s.step}`}>{s.detail}</li>
                ))}
              </ol>
            )}
            {m.text || (status === "streaming" && m.role === "agent" ? "…" : "")}
          </div>
        ))}
      </div>

      <form className="composer" onSubmit={submit}>
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Write a message…"
          disabled={status === "streaming"}
        />
        <button type="submit" disabled={status === "streaming" || !input.trim()}>
          Send
        </button>
      </form>

      <ObservabilityDrawer turn={turn} />

      <footer className="footnote">
        Dino Deliveries is a fictional company, built for a technical
        assessment. All policies, customers, and shipments are invented.
      </footer>
    </main>
  );
}
