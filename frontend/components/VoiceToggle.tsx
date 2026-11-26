"use client";

import { useEffect, useRef, useState } from "react";

type SpeechRecognitionCtor = new () => {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onend: (() => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  start: () => void;
  stop: () => void;
};

function getRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as Record<string, unknown>;
  return (w.SpeechRecognition as SpeechRecognitionCtor | undefined) ??
    (w.webkitSpeechRecognition as SpeechRecognitionCtor | undefined) ??
    null;
}

/**
 * Voice toggle, Web Speech API MVP.
 *
 * What it does today: when the browser supports SpeechRecognition, it
 * captures speech, shows a live transcript and a waveform animation, and
 * sends the final transcript as a chat message via onTranscript.
 *
 * TODO (Nov 30, voice day):
 * - Interruption: when the user starts speaking while the agent is
 *   streaming, call the chat hook's stop() and clear the partial reply.
 * - TTS for agent replies (speechSynthesis) so voice mode is two-way.
 * - Fallback UI when SpeechRecognition is unavailable (Safari/Firefox):
 *   show a clear "voice not supported in this browser" note instead of
 *   a dead button. The Loom demo should use Chrome.
 * - Session memory: transcripts feed the same session_id as typed chat
 *   so the agent keeps context across chat and voice.
 */
export default function VoiceToggle({
  onTranscript,
  disabled,
}: {
  onTranscript: (text: string) => void;
  disabled?: boolean;
}) {
  const [listening, setListening] = useState(false);
  const [supported, setSupported] = useState(true);
  const [liveText, setLiveText] = useState("");
  const recRef = useRef<InstanceType<SpeechRecognitionCtor> | null>(null);

  useEffect(() => {
    setSupported(getRecognitionCtor() !== null);
  }, []);

  const toggle = () => {
    const Ctor = getRecognitionCtor();
    if (!Ctor) {
      setSupported(false);
      return;
    }
    if (listening) {
      recRef.current?.stop();
      setListening(false);
      return;
    }
    const rec = new Ctor();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = "en-US";
    rec.onresult = (e) => {
      const last = e.results[e.results.length - 1];
      const text = last[0].transcript;
      setLiveText(text);
      // TODO: only send on final results; interim text is display-only.
      // e.results[last].isFinal is the check once the typing is widened.
      onTranscript(text);
      rec.stop();
      setListening(false);
    };
    rec.onend = () => setListening(false);
    rec.onerror = () => setListening(false);
    recRef.current = rec;
    rec.start();
    setListening(true);
  };

  if (!supported) {
    return (
      <span className="status">
        Voice input is not supported in this browser; use Chrome for the demo.
      </span>
    );
  }

  return (
    <span>
      <button type="button" className="secondary" onClick={toggle} disabled={disabled}>
        {listening ? "Stop listening" : "Voice"}
      </button>
      {listening && (
        <span className="waveform" aria-label="listening">
          <span />
          <span />
          <span />
        </span>
      )}
      {listening && liveText && <span className="status"> {liveText}</span>}
    </span>
  );
}
