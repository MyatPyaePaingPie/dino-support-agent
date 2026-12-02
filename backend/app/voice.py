"""Real-time voice: OpenAI Realtime over WebRTC, with our tools and our rules.

The browser talks to OpenAI directly (audio never passes through us), but
everything that matters stays on this server:

  POST /voice/session   mint a short-lived client secret. The real API key
                        never reaches the browser. The secret carries the same
                        system prompt, session state, recent history, and tool
                        list the chat agent uses.
  POST /voice/turn      the customer finished speaking (input_audio_buffer.
                        committed): the session's turn counter goes up, so
                        confirm_action's "not in the same turn" rule holds
                        for voice exactly as for chat.
  POST /voice/tool      a tool call from the voice model, run through the same
                        tools.run_tool (identity guard, timeout, retry) on the
                        same session row.
  POST /voice/message   a finished transcript (customer or agent), saved with
                        channel="voice", so typing after talking keeps context.

Difference from chat: chat commits a whole turn in one transaction; here
each call commits on its own, because a spoken turn has no single request
to wrap. A confirmed credit is recorded when confirm_action returns, even
if the customer interrupts the agent while it reads out the reference.

Cost guard: a call may last VOICE_MAX_SECONDS. The browser hangs up at the
limit, and this server refuses tool calls past it (plus a grace period), so
a client that ignores the timer cannot use our tools for longer.
"""

from __future__ import annotations

import hashlib
import json
import time

from . import agent, budget, config, llm, rag, sessions, tools

VOICE_GRACE_S = 60

VOICE_RULES = """Voice call rules:
- When the call starts, greet the customer in one short sentence and ask how you can help. Do not call a tool, and do not reopen an earlier request, until the customer asks for something on this call.
- You are on a live voice call. Speak in short, natural sentences. Never read out lists of sources, chunk ids, or markdown.
- When you need a tool, say at most a few words ("Let me check that") and call it in that same reply. Never end a reply on "let me check" without the tool call.
- When search_policies returns an answer, say that answer in your own words but keep every number, time window, fee, and condition exactly as given. If it says not covered, say you cannot answer that from Dino Deliveries policy.
- Saying is not doing. "I'll propose that" or "I'll go ahead" counts only if you call the tool in that same reply. When a verified customer asks for a credit, claim, redirect, booking, or cancellation, call execute_action right away (do not search policies first), using a shipment ID they already gave earlier in the call or chat. When it says eligible and they say yes, call confirm_action.
- A policy answer never decides eligibility: never offer an action from search_policies alone.
- Customer IDs and shipment IDs are spoken aloud: "C one zero zero one" means C-1001, "D D five zero zero zero one" means DD-50001. Repeat an ID back if you are unsure.
- If the customer interrupts you, stop and listen."""

# When each voice call started, by session id. In memory on purpose: one
# backend process (see sessions.py), and a restart simply ends the limit
# early for calls in flight, which errs on the side of spending less.
_call_started: dict[str, float] = {}


def realtime_tools() -> list[dict]:
    """The chat tool list in the Realtime shape (flat, no "function" wrapper, no strict flag)."""
    return [{"type": "function", "name": t["function"]["name"],
             "description": t["function"]["description"],
             "parameters": t["function"]["parameters"]}
            for t in tools.openai_tools()]


def instructions(sess: sessions.Session, past: list[dict], done: list[dict] | None = None) -> str:
    """System prompt + voice rules + trusted session state + the conversation so far.

    A Realtime session is configured once, at mint time, so earlier chat
    turns go in as text: that is how a call picks up where typing left off.
    """
    parts = [agent.SYSTEM_PROMPT, VOICE_RULES]
    if past:
        lines = [f"{'Customer' if m['role'] == 'user' else 'You'}: {m['content']}" for m in past]
        parts.append("Conversation so far (earlier in this session, oldest first):\n" + "\n".join(lines))
    # Last, where the voice model weighs it most: earlier in the prompt it
    # kept asking verified customers for their ID again.
    parts.append(agent._state_block(sess, "voice", done))
    if sess.verified_customer_id:
        parts.append("This customer is ALREADY verified. Never ask for their customer ID, name, or email again on "
                     "this call; account tools work now.")
    return "\n\n".join(parts)


def session_config(sess: sessions.Session, past: list[dict], done: list[dict] | None = None) -> dict:
    return {
        "type": "realtime",
        "model": config.REALTIME_MODEL,
        "instructions": instructions(sess, past, done),
        "output_modalities": ["audio"],
        "tools": realtime_tools(),
        "tool_choice": "auto",
        "max_output_tokens": 1024,
        "audio": {
            "input": {
                "transcription": {"model": config.REALTIME_TRANSCRIBE_MODEL, "language": "en"},
                # Server VAD: the model replies when the customer pauses, and
                # cancels its own reply the moment they start talking again.
                # threshold 0.7 (default 0.5) and near-field noise reduction:
                # at the defaults, breathing, typing and room noise cut the
                # agent off mid-sentence.
                "noise_reduction": {"type": "near_field"},
                "turn_detection": {"type": "server_vad", "create_response": True, "threshold": 0.7,
                                   "interrupt_response": True, "silence_duration_ms": 600},
            },
            "output": {"voice": config.REALTIME_VOICE},
        },
    }


async def mint(session_id: str | None) -> dict:
    """Create (or load) the session and mint a client secret for one call."""
    async with await rag.connect() as conn:
        sess = await sessions.load_or_create(conn, session_id)
        past = await sessions.history(conn, sess.id)
        done = await sessions.list_actions(conn, sess.id)
        await conn.commit()  # a brand-new session row must exist before /voice/tool uses it
    secret = await llm._openai().realtime.client_secrets.create(
        # The secret only has to last until the browser connects; the call
        # itself is limited by VOICE_MAX_SECONDS, not by this.
        expires_after={"anchor": "created_at", "seconds": 60},
        session=session_config(sess, past, done),
        # Recommended by OpenAI for ephemeral keys: a stable, non-identifying user id.
        extra_headers={"OpenAI-Safety-Identifier": hashlib.sha256(sess.id.encode()).hexdigest()[:64]},
    )
    _call_started[sess.id] = time.monotonic()
    # Voice usage is only visible to the browser, so reserve a full call's cost up front.
    await budget.charge(sess.id, config.VOICE_CALL_RESERVE_USD, voice_call=True)
    return {"session_id": sess.id, "client_secret": secret.value, "expires_at": secret.expires_at,
            "model": config.REALTIME_MODEL, "max_seconds": config.VOICE_MAX_SECONDS,
            "verified_customer_id": sess.verified_customer_id,
            # The browser gets token usage from OpenAI (response.done) and
            # prices it with this table, so prices live only in config.py.
            "prices_per_1m": config.REALTIME_PRICES_PER_1M}


def _call_open(session_id: str) -> bool:
    started = _call_started.get(session_id)
    return started is not None and time.monotonic() - started <= config.VOICE_MAX_SECONDS + VOICE_GRACE_S


async def next_turn(session_id: str) -> dict | None:
    async with await rag.connect() as conn:
        async with sessions.lock(session_id):
            sess = await sessions.find(conn, session_id)
            if sess is None:
                return None
            sess.turn += 1
            await sessions.save_state(conn, sess)
            await conn.commit()
    return {"turn": sess.turn}


async def save_message(session_id: str, role: str, text: str) -> bool:
    async with await rag.connect() as conn:
        async with sessions.lock(session_id):
            sess = await sessions.find(conn, session_id)
            if sess is None:
                return False
            await sessions.add_message(conn, sess.id, sess.turn, role, text, "voice")
            await conn.commit()
    return True


async def run_tool(session_id: str, name: str, arguments: str) -> dict | None:
    """Run one voice tool call. Returns None when the session does not exist.

    The reply carries `output` (JSON text for the model) plus what the UI
    shows: the step summary, a tool span, and for search_policies the
    retrieval event and the grounded-answer span, same shapes as /chat.
    """
    if not _call_open(session_id):
        result = tools.ToolResult(False, {"error": "This voice call has reached its time limit. Tell the "
                                                    "customer the call is ending and they can continue by typing."},
                                  "Blocked: voice call time limit")
        return _reply(name, result, 0, 0, None)
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        args = None
    async with await rag.connect() as conn:
        async with sessions.lock(session_id):
            sess = await sessions.find(conn, session_id)
            if sess is None:
                return None
            ctx = tools.TurnContext(conn, sess)
            if not isinstance(args, dict):
                result, ms, attempts = tools.ToolResult(False, {"error": "Arguments were not valid JSON."},
                                                        "Bad arguments"), 0, 0
            else:
                result, ms, attempts = await tools.run_tool(ctx, name, args)
            await sessions.save_state(conn, sess)
            await conn.commit()
    reply = _reply(name, result, ms, attempts, ctx)
    embed = sum(r.retrieval.embed_cost_usd for r in ctx.policy_answers if r.retrieval)
    await budget.charge(session_id, sum(s.get("cost_usd", 0) for s in reply["spans"]) + embed)
    return reply


def _reply(name: str, result: tools.ToolResult, ms: int, attempts: int,
           ctx: tools.TurnContext | None) -> dict:
    spans = [{"kind": "tool", "name": name, "latency_ms": ms, "ok": result.ok,
              "attempts": attempts, "summary": result.summary}]
    retrieval = None
    if ctx and name == "search_policies" and ctx.policy_answers:
        r = ctx.policy_answers[-1]
        if r.retrieval:
            retrieval = agent._retrieval_event(r)
        if r.llm_call:
            spans.append({**agent._span_llm(0, r.llm_call), "name": "grounded answer"})
    reply = {"output": json.dumps(result.data, default=str), "ok": result.ok, "summary": result.summary,
             "spans": spans, "retrieval": retrieval,
             "actions": ctx.actions_done if ctx else [], "tickets": ctx.tickets if ctx else [],
             "cited": [h.chunk_id for h in agent._cited(ctx)]}
    if ctx:  # only a tool that actually ran knows the session's verification state
        reply["verified_customer_id"] = ctx.session.verified_customer_id
    return reply

