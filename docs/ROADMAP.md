# Roadmap to submission (due 2026-12-02)

What is done is on `main` and live. This file is the plan for what remains,
in build order. Each section lists what we will build, how we will know it
works, and the cost or risk it carries.

## Done (live)
- RAG over policies: hybrid search, confidence gate (answer >= 0.40, escalate < 0.30), grounded JSON answers with verified citations.
- Agent loop: 11 guarded tools, two-phase actions (confirm in a later turn), verification lockout, step limit with escalation to a ticket.
- Session memory in Postgres, shared by chat and voice channels; restore after reload.
- Observability drawer: spans, latency, tokens, cost, actions, tickets, retrieval table.
- Evals: agent 16/16, answers 26/26 in-scope + 8/8 declined, 25 unit tests.

## 1. Real-time voice (Nov 29)
The agent listens and talks back, and you can interrupt it.

- `POST /voice/session` on the backend mints an OpenAI Realtime ephemeral key (short-lived; the real key never reaches the browser). It also returns the session id and the same system prompt and tool list the chat agent uses.
- The browser connects to OpenAI Realtime over WebRTC directly (low latency; audio does not pass through our backend).
- Tool calls from the voice model are relayed to `POST /voice/tool`, which runs the same `tools.run_tool` with the same guards and the same session row. No second set of rules for voice.
- Transcripts from both sides stream into the chat as messages with `channel=voice`, and are saved through `sessions.add_message`, so typing after talking keeps the context.
- Interruption: server VAD; when the user starts speaking, cancel the response and cut playback.
- Waveform: an AnalyserNode on the mic and on the agent's audio track.
- Fallback: if Realtime is unavailable (no key, error, unsupported browser), the mic button falls back to Web Speech recognition plus browser speech synthesis over the normal `/chat` path.

Done when: a spoken credit request is verified, proposed, and confirmed by voice in the next turn; the drawer shows the tool spans; barging in stops the agent mid-sentence.

Risk: policy answers by voice. The voice model may paraphrase a grounded answer; the plan is that it reads `search_policies` output and the eval checks a voice transcript for the cited facts.

## 2. Resilience and cost guards (Nov 30)
- A "simulate failure" toggle in the UI (uses `SIMULATE_TOOL_FAILURE`) to demo retries, model fallback, and the escalation path.
- Per-IP rate limit, a per-session token budget, and a daily spend cap that turns the agent into "please try later" instead of spending past the OpenAI cap.
- Multi-instance note: the per-session lock is in-process; document `SELECT ... FOR UPDATE` as the scale-out path.

## 3. Production hygiene (Dec 1)
- Separate the dev and production databases (today local dev writes to the live DB, so a re-seed changes production at once).
- Mixed-topic retrieval: a question that spans two policies can lose one section; test a per-section query split or a larger candidate pool.
- Restored conversations come back without their step timelines; store the steps with the message.

## 4. Submission (Dec 1 to 2)
- README: architecture diagram, request lifecycle, chunking, guards, eval method and its caveat (the eval questions were written by the policy author), trade-offs.
- Secret scan of the full history, then make the repo public.
- 5 to 8 minute Loom: chat flow, voice flow with interruption, drawer, a failure demo, the code tour.
