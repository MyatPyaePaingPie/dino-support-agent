"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { API_URL, type ChatBridge, type Span, type Trace } from "./useChat";

export type VoiceStatus = "idle" | "connecting" | "live";

type Prices = { text_in: number; text_out: number; audio_in: number; audio_out: number };

/** One spoken exchange: the customer's utterance and everything the agent did about it. */
type VoiceTurn = {
  userId: number | null;
  agentId: number;
  started: number;
  responseStarted: number;
  agentText: string;
  spans: Span[];
  tokensIn: number;
  tokensOut: number;
  cost: number;
  actions: Trace["actions"];
  tickets: string[];
  cited: string[];
};

type Live = {
  pc?: RTCPeerConnection;
  dc?: RTCDataChannel;
  mic?: MediaStream;
  ctx?: AudioContext;
  audio?: HTMLAudioElement;
  timer?: number;
  session?: string;
  model?: string;
  prices?: Prices;
  verified: string | null;
  turn?: VoiceTurn;
  chain: Promise<unknown>;
  userItems: Map<string, number>;   // OpenAI item id -> our message id, for late transcripts
};

async function post(path: string, body: object) {
  const r = await fetch(`${API_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) {
    const detail = await r.json().then((j) => j.detail).catch(() => null);
    throw Object.assign(new Error(detail ?? `${path} returned ${r.status}`), { status: r.status });
  }
  return r.json();
}

function analyser(ctx: AudioContext, stream: MediaStream): AnalyserNode {
  const an = ctx.createAnalyser();
  an.fftSize = 256;
  // Not connected to the speakers: the analyser only reads levels for the waveform.
  ctx.createMediaStreamSource(stream).connect(an);
  return an;
}

/**
 * Live voice: OpenAI Realtime over WebRTC, wired into the same chat.
 *
 * Audio goes browser <-> OpenAI directly. Everything with consequences goes
 * through our backend (backend/app/voice.py): the turn counter, every tool
 * call (same guards as chat), and the saved transcripts. The browser only
 * relays; it decides nothing.
 *
 * Ordering: backend calls run through one promise chain, so a turn bump
 * always lands before the tool calls of the reply that follows it. That
 * is what keeps "propose and confirm in the same breath" impossible.
 */
export function useVoice(bridge: ChatBridge) {
  const [status, setStatus] = useState<VoiceStatus>("idle");
  const [speaking, setSpeaking] = useState<"user" | "agent" | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [maxSeconds, setMaxSeconds] = useState(300);
  const [analysers, setAnalysers] = useState<{ mic: AnalyserNode | null; agent: AnalyserNode | null }>(
    { mic: null, agent: null });
  const r = useRef<Live>({ verified: null, chain: Promise.resolve(), userItems: new Map() });

  const enqueue = (fn: () => Promise<unknown>) => {
    r.current.chain = r.current.chain.then(fn).catch((e: Error) => bridge.notice(`Voice: ${e.message}`));
  };
  const send = (event: object) => {
    const dc = r.current.dc;
    if (dc && dc.readyState === "open") dc.send(JSON.stringify(event));
  };

  const priceIt = (u: any): number => {
    const p = r.current.prices;
    if (!p) return 0;
    const i = u.input_token_details ?? {}, o = u.output_token_details ?? {};
    return ((i.text_tokens ?? 0) * p.text_in + (i.audio_tokens ?? 0) * p.audio_in
      + (o.text_tokens ?? 0) * p.text_out + (o.audio_tokens ?? 0) * p.audio_out) / 1e6;
  };

  /** Rebuild the drawer's trace for the current spoken turn. */
  const publish = () => {
    const t = r.current.turn;
    if (!t) return;
    const trace: Trace = {
      latency_ms: Math.round(performance.now() - t.started),
      tokens: t.tokensIn + t.tokensOut, tokens_in: t.tokensIn, tokens_out: t.tokensOut,
      cost_usd: t.cost, model: r.current.model ?? null, fell_back: false, fallback_reason: "",
      outcome: t.tickets.length ? "escalated" : "answered",
      cited: t.cited, actions: t.actions, tickets: t.tickets,
      verified_customer_id: r.current.verified, spans: [...t.spans],
    };
    bridge.setTurn((prev) => (prev?.voice ? { ...prev, trace } : prev));
  };

  const beginTurn = (userText: string | null, typed = false): VoiceTurn => {
    const userId = userText === null ? null
      : bridge.addMessage({ role: "user", text: userText, channel: typed ? "chat" : "voice" });
    const agentId = bridge.addMessage({ role: "agent", text: "", steps: [] });
    const now = performance.now();
    r.current.turn = { userId, agentId, started: now, responseStarted: now, agentText: "", spans: [],
                       tokensIn: 0, tokensOut: 0, cost: 0, actions: [], tickets: [], cited: [] };
    bridge.setTurn({ question: userText ?? "(voice call started)", retrieval: null, trace: null, voice: true });
    return r.current.turn;
  };
  const currentTurn = () => r.current.turn ?? beginTurn(null);

  const runTools = (t: VoiceTurn, calls: any[]) => enqueue(async () => {
    for (const c of calls) {
      const label = String(c.name).replace(/_/g, " ");
      bridge.updateMessage(t.agentId, (m) => ({
        ...m, steps: [...(m.steps ?? []), { id: c.call_id, kind: "tool", detail: `Running: ${label}`, state: "running" }],
      }));
      let output: string;
      try {
        const res = await post("/voice/tool", { session_id: r.current.session, name: c.name, arguments: c.arguments });
        output = res.output;
        bridge.updateMessage(t.agentId, (m) => ({
          ...m, steps: (m.steps ?? []).map((s) =>
            s.id === c.call_id ? { ...s, detail: res.summary, state: res.ok ? "ok" : "failed" } : s),
        }));
        t.spans.push(...res.spans);
        t.cost += res.spans.reduce((sum: number, s: Span) => sum + (s.cost_usd ?? 0), 0);
        t.actions.push(...res.actions.map((a: any) => ({ action: a.action, reference: a.reference,
                                                         amount_usd: a.amount_usd ?? null })));
        t.tickets.push(...res.tickets);
        t.cited = [...new Set([...t.cited, ...res.cited])];
        if (res.retrieval) bridge.setTurn((x) => (x?.voice ? { ...x, retrieval: res.retrieval } : x));
        if (res.verified_customer_id !== undefined) {
          r.current.verified = res.verified_customer_id;
          bridge.setVerified(res.verified_customer_id);
        }
      } catch {
        output = JSON.stringify({ error: "The support system could not be reached. Apologize and suggest the "
                                         + "customer types their request instead." });
        bridge.updateMessage(t.agentId, (m) => ({
          ...m, steps: (m.steps ?? []).map((s) =>
            s.id === c.call_id ? { ...s, detail: `${label}: could not reach the backend`, state: "failed" } : s),
        }));
      }
      send({ type: "conversation.item.create", item: { type: "function_call_output", call_id: c.call_id, output } });
    }
    send({ type: "response.create" });  // let the model speak about the results
    publish();
  });

  const onResponseDone = (resp: any) => {
    const t = currentTurn();
    const cancelled = resp.status === "cancelled";  // the customer talked over the agent
    if (resp.usage) {
      const cost = priceIt(resp.usage);
      t.tokensIn += resp.usage.input_tokens ?? 0;
      t.tokensOut += resp.usage.output_tokens ?? 0;
      t.cost += cost;
      t.spans.push({ kind: "llm", name: "voice response", model: r.current.model,
                     latency_ms: Math.round(performance.now() - t.responseStarted),
                     tokens_in: resp.usage.input_tokens, tokens_out: resp.usage.output_tokens,
                     cost_usd: cost, note: cancelled ? "interrupted by the customer" : "" });
    }
    const said = (resp.output ?? []).filter((i: any) => i.type === "message")
      .flatMap((i: any) => i.content ?? []).map((c: any) => c.transcript ?? c.text ?? "").join(" ").trim();
    if (said) {
      if (cancelled) bridge.updateMessage(t.agentId, (m) => ({ ...m, text: `${m.text} (interrupted)` }));
      const text = cancelled ? `${said} (interrupted)` : said;
      enqueue(() => post("/voice/message", { session_id: r.current.session, role: "assistant", text }));
    }
    const calls = (resp.output ?? []).filter((i: any) => i.type === "function_call");
    if (calls.length && !cancelled) runTools(t, calls);
    setSpeaking(null);
    publish();
  };

  const handle = (event: any) => {
    switch (event.type) {
      case "input_audio_buffer.speech_started":
        setSpeaking("user");
        break;
      case "input_audio_buffer.committed": {
        // The customer finished an utterance, before the model replies: a new turn.
        const t = beginTurn("…");
        if (t.userId) r.current.userItems.set(event.item_id, t.userId);
        enqueue(() => post("/voice/turn", { session_id: r.current.session }));
        break;
      }
      case "conversation.item.input_audio_transcription.completed": {
        const id = r.current.userItems.get(event.item_id);
        const text = String(event.transcript ?? "").trim();
        if (id) bridge.updateMessage(id, (m) => ({ ...m, text: text || "(couldn't make that out)" }));
        if (id && r.current.turn?.userId === id) bridge.setTurn((x) => (x?.voice ? { ...x, question: text } : x));
        if (text) enqueue(() => post("/voice/message", { session_id: r.current.session, role: "user", text }));
        break;
      }
      case "response.created": {
        const t = currentTurn();
        t.responseStarted = performance.now();
        if (t.agentText) {  // a second reply in the same turn (after tools): keep one bubble
          t.agentText += " ";
          bridge.updateMessage(t.agentId, (m) => ({ ...m, text: `${m.text} ` }));
        }
        setSpeaking("agent");
        break;
      }
      case "response.output_audio_transcript.delta": {
        const t = currentTurn();
        t.agentText += event.delta;
        bridge.updateMessage(t.agentId, (m) => ({ ...m, text: m.text + event.delta }));
        break;
      }
      case "response.done":
        onResponseDone(event.response);
        break;
      case "error":
        bridge.notice(`Voice: ${event.error?.message ?? "something went wrong"}`);
        break;
    }
  };

  const end = useCallback(() => {
    const c = r.current;
    window.clearInterval(c.timer);
    c.dc?.close();
    c.pc?.close();
    c.mic?.getTracks().forEach((t) => t.stop());
    c.ctx?.close().catch(() => {});
    if (c.audio) c.audio.srcObject = null;
    Object.assign(c, { pc: undefined, dc: undefined, mic: undefined, ctx: undefined, audio: undefined,
                       timer: undefined, turn: undefined });
    c.userItems.clear();
    setStatus("idle");
    setSpeaking(null);
    setElapsed(0);
    setAnalysers({ mic: null, agent: null });
  }, []);

  useEffect(() => end, [end]);  // hang up if the page goes away

  const start = useCallback(async () => {
    if (r.current.pc) return;
    if (typeof RTCPeerConnection === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      bridge.notice("Live voice isn't supported in this browser. Tap the mic button to speak a message instead.");
      return;
    }
    setStatus("connecting");
    let stage = "mic";
    try {
      // Ask for the mic first: the call key lives 60 seconds, a permission prompt can take longer.
      const mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      r.current.mic = mic;
      stage = "session";
      const s = await post("/voice/session", { session_id: bridge.getSession() });
      bridge.setSession(s.session_id);
      Object.assign(r.current, { session: s.session_id, model: s.model, prices: s.prices_per_1m,
                                 verified: s.verified_customer_id });
      setMaxSeconds(s.max_seconds);

      const ctx = new AudioContext();
      r.current.ctx = ctx;
      const micAnalyser = analyser(ctx, mic);
      setAnalysers({ mic: micAnalyser, agent: null });

      const pc = new RTCPeerConnection();
      r.current.pc = pc;
      const audio = new Audio();
      audio.autoplay = true;
      r.current.audio = audio;
      pc.ontrack = (e) => {
        audio.srcObject = e.streams[0];
        setAnalysers({ mic: micAnalyser, agent: analyser(ctx, e.streams[0]) });
      };
      mic.getTracks().forEach((track) => pc.addTrack(track, mic));
      pc.onconnectionstatechange = () => {
        if (pc.connectionState === "failed" || pc.connectionState === "disconnected") {
          bridge.notice("The voice call dropped. You can start it again, or keep typing.");
          end();
        }
      };

      const dc = pc.createDataChannel("oai-events");
      r.current.dc = dc;
      dc.onmessage = (e) => handle(JSON.parse(e.data));
      dc.onopen = () => {
        setStatus("live");
        const began = performance.now();
        r.current.timer = window.setInterval(() => {
          const sec = (performance.now() - began) / 1000;
          setElapsed(sec);
          if (sec >= s.max_seconds) {
            bridge.notice(`Voice calls are limited to ${Math.round(s.max_seconds / 60)} minutes to keep costs down. `
                          + "You can start another call or keep typing; the agent remembers this one.");
            end();
          }
        }, 250);
        send({ type: "response.create" });  // the agent greets first (see VOICE_RULES)
      };

      stage = "connect";
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      const answer = await fetch("https://api.openai.com/v1/realtime/calls", {
        method: "POST",
        body: offer.sdp,
        headers: { Authorization: `Bearer ${s.client_secret}`, "Content-Type": "application/sdp" },
      });
      if (!answer.ok) throw new Error(`Realtime returned ${answer.status}`);
      await pc.setRemoteDescription({ type: "answer", sdp: await answer.text() });
    } catch (e) {
      end();
      if ((e as { status?: number }).status === 429) return bridge.notice((e as Error).message);
      bridge.notice(stage === "mic"
        ? "Microphone access was blocked. Allow it in your browser to talk live, or type instead."
        : `Live voice is unavailable right now (${(e as Error).message}). Tap the mic button to speak a `
          + "message instead; replies will be read aloud.");
    }
  }, [bridge, end]);

  /** Typed text during a call goes into the call, so the agent hears it in context. */
  const sendText = useCallback((text: string) => {
    if (r.current.dc?.readyState !== "open") return false;
    beginTurn(text, true);
    enqueue(async () => {
      await post("/voice/turn", { session_id: r.current.session });
      await post("/voice/message", { session_id: r.current.session, role: "user", text });
    });
    send({ type: "conversation.item.create",
           item: { type: "message", role: "user", content: [{ type: "input_text", text }] } });
    send({ type: "response.create" });
    return true;
  }, []);

  return { status, speaking, elapsed, maxSeconds, analysers, start, end, sendText };
}
