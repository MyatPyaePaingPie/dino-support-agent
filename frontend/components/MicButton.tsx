"use client";

import { useEffect, useRef, useState } from "react";

type Recognition = {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult:
    | ((e: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void)
    | null;
  onend: (() => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  start: () => void;
  stop: () => void;
};
type RecognitionCtor = new () => Recognition;

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as Record<string, unknown>;
  return (w.SpeechRecognition as RecognitionCtor | undefined) ??
    (w.webkitSpeechRecognition as RecognitionCtor | undefined) ?? null;
}

/**
 * Mic button: browser speech recognition (Web Speech API), the voice
 * fallback path. Realtime speech-to-speech replaces it as the primary
 * voice mode; this stays for browsers or failures where Realtime is out.
 *
 * Interim guesses are shown live (onInterim) but never sent; only text the
 * recognizer marks final is sent, once per utterance (onFinal).
 */
export default function MicButton({
  onFinal,
  onInterim,
  disabled,
}: {
  onFinal: (text: string) => void;
  onInterim: (text: string) => void;
  disabled?: boolean;
}) {
  const [listening, setListening] = useState(false);
  const [supported, setSupported] = useState(true);
  const recRef = useRef<Recognition | null>(null);
  // Results keep arriving for a moment after stop(); this stops a second send.
  const sentRef = useRef(false);

  useEffect(() => {
    setSupported(recognitionCtor() !== null);
  }, []);

  const toggle = () => {
    const Ctor = recognitionCtor();
    if (!Ctor) return setSupported(false);
    if (listening) {
      recRef.current?.stop();
      setListening(false);
      onInterim("");
      return;
    }
    const rec = new Ctor();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = "en-US";
    sentRef.current = false;
    rec.onresult = (e) => {
      let finalText = "";
      let interimText = "";
      for (let i = 0; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) finalText += r[0].transcript;
        else interimText += r[0].transcript;
      }
      onInterim((finalText + interimText).trim());
      if (finalText.trim() && !sentRef.current) {
        sentRef.current = true;
        rec.stop();
        setListening(false);
        onInterim("");
        onFinal(finalText.trim());
      }
    };
    rec.onend = () => setListening(false);
    rec.onerror = () => {
      setListening(false);
      onInterim("");
    };
    recRef.current = rec;
    rec.start();
    setListening(true);
  };

  const label = !supported
    ? "Voice input needs Chrome or Edge"
    : listening ? "Stop listening" : "Speak your message";

  return (
    <button
      type="button"
      className={`mic ${listening ? "listening" : ""}`}
      onClick={toggle}
      disabled={disabled || !supported}
      aria-label={label}
      title={label}
    >
      <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
        <rect x="9" y="3" width="6" height="11" rx="3" fill="currentColor" />
        <path d="M6 11a6 6 0 0 0 12 0" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
        <path d="M12 17v4M9 21h6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      </svg>
    </button>
  );
}
