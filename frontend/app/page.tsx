"use client";

import { useEffect, useRef, useState } from "react";
import { useChat } from "../lib/useChat";
import MicButton from "../components/MicButton";
import ObservabilityDrawer from "../components/ObservabilityDrawer";
import Waveform from "../components/Waveform";
import { useVoice } from "../lib/useVoice";

// No customer or shipment IDs here: a support page that hands out real
// account details would undercut the identity check. Clicking an account
// question shows that check instead (the agent asks who you are first).
// Demo IDs live in the README.
const STARTERS = [
  "My hatchling arrived late. Can I get a credit?",
  "Where is my shipment right now?",
  "Do you ship carnivores on the Basic plan?",
];

const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

const STEP_ICON: Record<string, string> = { running: "◌", ok: "✓", failed: "✕", info: "·", warn: "!" };

export default function ChatPage() {
  const { messages, status, turn, verified, send, stop, reset, bridge } = useChat();
  const voice = useVoice(bridge);
  const live = voice.status !== "idle";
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
    if (voice.status === "live") voice.sendText(input.trim());  // typed during a call: into the call
    else send(input.trim(), "chat");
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
          <button type="button" className="ghost" onClick={() => { voice.end(); reset(); }} disabled={busy}>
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

      {live && (
        <div className="voicebar" role="status">
          <span className={`dot ${voice.speaking ?? ""}`} aria-hidden="true" />
          <span className="state">
            {voice.status === "connecting" ? "Connecting…"
              : voice.speaking === "user" ? "Listening…"
              : voice.speaking === "agent" ? "Agent speaking (talk to interrupt)"
              : "Live call: just talk"}
          </span>
          <Waveform mic={voice.analysers.mic} agent={voice.analysers.agent} />
          <span className="muted timer">{clock(voice.elapsed)} / {clock(voice.maxSeconds)}</span>
          <button type="button" className="end" onClick={voice.end}>End call</button>
        </div>
      )}

      <form className="composer" onSubmit={submit}>
        <input
          value={heard || input}
          onChange={(e) => setInput(e.target.value)}
          placeholder={heard ? "" : live ? "On a call. You can also type here…" : "Write a message, or tap the mic…"}
          disabled={busy}
          readOnly={!!heard}
          className={heard ? "hearing" : ""}
          aria-label="Message"
        />
        <MicButton onInterim={setHeard} onFinal={(t) => send(t, "voice")} disabled={busy || live} />
        <button
          type="button"
          className={`call ${live ? "on" : ""}`}
          onClick={live ? voice.end : voice.start}
          disabled={busy || voice.status === "connecting"}
          aria-label={live ? "End the voice call" : "Start a live voice call"}
          title={live ? "End the voice call" : "Live voice call (talk and interrupt)"}
        >
          <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
            <path fill="currentColor" d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.6a1 1 0 0 1-.25 1z" />
          </svg>
        </button>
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
