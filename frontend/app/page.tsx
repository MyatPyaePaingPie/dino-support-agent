"use client";

import { useEffect, useRef, useState } from "react";
import { useChat } from "../lib/useChat";
import MicButton from "../components/MicButton";
import ObservabilityDrawer from "../components/ObservabilityDrawer";

const STARTERS = [
  "I'm Ava Chen, customer C-1001. My hatchling DD-50001 arrived late. Can I get a credit?",
  "Marcus Webb, C-1002. My egg DD-50003 arrived cracked.",
  "Do you ship carnivores on the Basic plan?",
];

const STEP_ICON: Record<string, string> = { running: "◌", ok: "✓", failed: "✕", info: "·", warn: "!" };

export default function ChatPage() {
  const { messages, status, turn, verified, send, stop, reset } = useChat();
  const [input, setInput] = useState("");
  const [heard, setHeard] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  const busy = status === "streaming";

  // Braces matter: an effect may return only a cleanup function, and
  // scrollIntoView returns a value in newer browsers, which React then
  // tries to call on unmount ("destroy is not a function").
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || busy) return;
    send(input.trim(), "chat");
    setInput("");
  };

  return (
    <main className="container">
      <header className="brand">
        <div className="logo" aria-hidden="true">🦕</div>
        <div className="titles">
          <h1>Dino Deliveries Support</h1>
          <p className="subtitle">Live dinosaurs, hatchlings, and eggs, delivered with care.</p>
        </div>
        <div className="header-actions">
          <span className={`badge ${verified ? "on" : ""}`}>
            {verified ? `Verified · ${verified}` : "Not verified"}
          </span>
          <button type="button" className="ghost" onClick={reset} disabled={busy}>
            New conversation
          </button>
        </div>
      </header>

      <section className="chat" aria-live="polite">
        {messages.length === 0 && (
          <div className="welcome">
            <p>
              Hi! I can answer questions about our policies, track your shipments, and sort out credits,
              claims, and contracts. Type, or tap the mic and talk.
            </p>
            <div className="starters">
              {STARTERS.map((s) => (
                <button key={s} type="button" className="chip" onClick={() => send(s, "chat")} disabled={busy}>
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <div key={m.id} className={`msg ${m.role}`}>
            {m.role === "user" && m.channel === "voice" && (
              <span className="via" title="Sent by voice">🎙 voice</span>
            )}
            {m.steps && m.steps.length > 0 && (
              <ol className="steps">
                {m.steps.map((s) => (
                  <li key={s.id} className={`step ${s.state}`}>
                    <span className="icon">{STEP_ICON[s.state]}</span>
                    {s.detail}
                  </li>
                ))}
              </ol>
            )}
            {m.text || (busy && m.role === "agent" ? <span className="typing">thinking</span> : "")}
          </div>
        ))}
        <div ref={endRef} />
      </section>

      <form className="composer" onSubmit={submit}>
        <input
          value={heard || input}
          onChange={(e) => setInput(e.target.value)}
          placeholder={heard ? "" : "Write a message, or tap the mic…"}
          disabled={busy}
          readOnly={!!heard}
          className={heard ? "hearing" : ""}
          aria-label="Message"
        />
        <MicButton onInterim={setHeard} onFinal={(t) => send(t, "voice")} disabled={busy} />
        {busy ? (
          <button type="button" className="send stop" onClick={stop}>
            Stop
          </button>
        ) : (
          <button type="submit" className="send" disabled={!input.trim() || !!heard}>
            Send
          </button>
        )}
      </form>

      <ObservabilityDrawer turn={turn} />

      <footer className="footnote">
        Dino Deliveries is a fictional company, built for a technical assessment. All policies, customers,
        and shipments are invented.
      </footer>
    </main>
  );
}
