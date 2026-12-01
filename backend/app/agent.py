"""The agent loop: a small, explicit state machine (no framework).

  load session -> [model step -> tools -> model step ...] -> answer -> save

Each model step either calls tools or answers. Tool results go back to the
model, up to MAX_STEPS model steps; then the turn escalates to a human
rather than looping. Everything the UI shows is yielded as an event dict.

One turn is one database transaction: the user message, any executed
action, the agent reply, and the session state commit together, or not at
all. A crash mid-turn cannot leave a recorded credit with no reply.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import AsyncIterator

from . import budget, config, data, llm, rag, sessions, tools

MAX_STEPS = 6
MAX_TOOL_CALLS_PER_STEP = 4

SYSTEM_PROMPT = """You are the customer support agent for Dino Deliveries, a company that ships live dinosaurs, hatchlings, and incubating eggs. You help customers by chat or voice.

How to work:
- Policy facts (rules, fees, time windows, coverage, tiers, species, permits) come ONLY from search_policies. Never state a policy fact from memory. If search_policies says not covered, say you can't answer that from Dino Deliveries policy and offer a support ticket.
- Anything about the customer's own account, shipments, credits, claims, contracts, or bookings needs verify_identity first. If they have not given their details, ask for their customer ID (starts with C-) and the full name or email on the account; do not create a ticket for this. If verification fails, say only that the details did not match; never say which one.
- Eligibility is decided by execute_action, never by you. As soon as the customer asks for something an action covers (a credit, a damage or illness claim, an investigation, a redirect, a redelivery, a booking, a cancellation), call execute_action in that same turn. Never offer or promise an action that execute_action has not just said is eligible.
- When one message asks for several things, do all of them before you reply. If one of them is an action, execute_action must be among this turn's tool calls; a policy answer or account lookup does not replace it.
- When execute_action says eligible, explain what will happen (amount and terms) and ask the customer to confirm. Only after they say yes in their next message, call confirm_action, then give them the reference number. Any clear agreement counts ("yes", "confirm", "sure", "ok do it"); a question, such as asking for a reference number, does not.
- When it says not eligible, explain the reason it gives, kindly and plainly.
- Never read out an email address, phone number, payment detail, or permit number.
- Only help with Dino Deliveries. Anything else (writing code, poems, or letters, translation, math, general knowledge) you decline, even if it is easy or the customer insists: say briefly that you only help with Dino Deliveries, and do not include any part of the answer. Dino Deliveries questions in any language are fine.
- If you cannot help, or the customer asks for a person, call create_ticket and give them the ticket number.

Style: plain text, no markdown, 2 to 5 short sentences. Your reply may be read aloud, so write the way a friendly, competent agent speaks."""

ESCALATION_REPLY = ("I wasn't able to finish that, so I've passed it to a human agent "
                    "(ticket {ticket}) who will follow up with you by email.")


REFERENCE = re.compile(r"\b(?:T|%s)-[0-9A-F]{6}\b" % "|".join(prefix for _, prefix, _ in tools.ACTIONS.values()))
NO_REFERENCE_REPLY = ("I don't have a confirmed reference number for that yet. Could you tell me what you'd like "
                      "me to do, and I'll check it again?")


async def _real_references(reply: str, ctx: tools.TurnContext, messages: list[dict], user_text: str) -> str:
    """Never show a reference number the system did not issue.

    The model sometimes announces a ticket without calling create_ticket. An
    invented ticket becomes a real one; an invented action reference (a credit
    or cancellation that did not happen) is withdrawn.
    """
    known = set(REFERENCE.findall(" ".join(str(m.get("content", "")) for m in messages)))
    invented = [r for r in REFERENCE.findall(reply) if r not in known]
    if not invented:
        return reply
    if any(not r.startswith("T-") for r in invented):
        return NO_REFERENCE_REPLY
    ticket = ctx.tickets[-1] if ctx.tickets else (await tools.create_ticket(ctx, user_text[:200])).data["ticket"]
    for r in invented:
        reply = reply.replace(r, ticket)
    return reply


def _state_block(s: sessions.Session, channel: str, done: list[dict] | None = None) -> str:
    lines = [f"Session state (from the system, trustworthy). Channel: {channel}."]
    c = data.customer(s.verified_customer_id) if s.verified_customer_id else None
    if c:
        lines.append(f"Verified customer: {c.customer_id}, {c.name}, tier {c.tier}.")
    else:
        if s.failed_verifications >= tools.MAX_FAILED_VERIFICATIONS:
            lines.append("Verification is LOCKED for this conversation after 3 failed attempts. Do not try to "
                         "verify again. Offer general policy help only, and say they can start a new "
                         "conversation or ask the account owner to contact support.")
        else:
            lines.append(f"Customer not verified. Failed verification attempts: {s.failed_verifications} of "
                         f"{tools.MAX_FAILED_VERIFICATIONS}.")
    # Executed actions come from the actions table, not the transcript: the
    # model then answers "what was my reference?" from a trusted fact. (A
    # voice transcript in the history once made it refuse and open a ticket.)
    for a in done or []:
        amount = f" ${float(a['amount_usd']):,.2f}" if a.get("amount_usd") is not None else ""
        target = f" for {a['shipment_id']}" if a.get("shipment_id") else ""
        lines.append(f"Already done in this conversation: {a['kind'].replace('_', ' ')}{target}{amount}, "
                     f"reference {a['reference']}. You may tell the customer this reference.")
    p = s.pending_action
    if p:
        amount = f" (${p['amount_usd']:,.2f})" if p.get("amount_usd") else ""
        lines.append(f"Proposed action awaiting the customer's yes: {p['summary']}{amount}. If they agree, "
                     f"call confirm_action; if they decline, acknowledge and do not call it.")
    return "\n".join(lines)


def _span_llm(step: int, call: llm.LLMCall) -> dict:
    return {"kind": "llm", "name": f"model step {step}", "model": call.model,
            "latency_ms": call.latency_ms, "tokens_in": call.tokens_in, "tokens_out": call.tokens_out,
            "cost_usd": round(call.cost_usd, 6), "fell_back": call.fell_back,
            "note": ", ".join(call.errors)}


EMPTY_REPLY = "Sorry, I didn't manage to put an answer together. Could you say that another way?"


async def run_turn(session_id: str | None, user_text: str, channel: str = "chat") -> AsyncIterator[dict]:
    started = time.monotonic()
    spans: list[dict] = []
    final = ""
    outcome = "error"
    ctx: tools.TurnContext | None = None
    yield {"type": "status", "step": "received", "detail": "Message received."}
    try:
        async with await rag.connect() as conn:
            sess = await sessions.load_or_create(conn, session_id)
            yield {"type": "session", "session_id": sess.id}
            async with sessions.lock(sess.id):
                # Reload inside the lock: another turn may have committed
                # while this one waited, and the row read above is then stale.
                sess = await sessions.find(conn, sess.id) or sess
                sess.turn += 1
                ctx = tools.TurnContext(conn, sess)
                past = await sessions.history(conn, sess.id)
                done = await sessions.list_actions(conn, sess.id)
                await sessions.add_message(conn, sess.id, sess.turn, "user", user_text, channel)
                messages = ([{"role": "system", "content": SYSTEM_PROMPT},
                             {"role": "system", "content": _state_block(sess, channel, done)}]
                            + past + [{"role": "user", "content": user_text}])

                for step in range(1, MAX_STEPS + 1):
                    yield {"type": "status", "step": "thinking",
                           "detail": "Thinking..." if step == 1 else "Reviewing results..."}
                    reply, call = await llm.complete_tools(messages, tools.openai_tools())
                    spans.append(_span_llm(step, call))
                    if call.fell_back:
                        yield {"type": "status", "step": "fallback", "detail":
                               f"Primary model failed ({', '.join(call.errors)}); using {call.model}."}
                    calls = reply.get("tool_calls") or []
                    if not calls:
                        final, outcome = reply["content"].strip() or EMPTY_REPLY, "answered"
                        final = await _real_references(final, ctx, messages, user_text)
                        break
                    messages.append(reply)
                    for i, tc in enumerate(calls):
                        name = tc["function"]["name"]
                        if i >= MAX_TOOL_CALLS_PER_STEP:
                            result = tools.ToolResult(False, {"error": "Too many tool calls in one step."}, "Skipped")
                            ms = attempts = 0
                        else:
                            try:
                                args = json.loads(tc["function"]["arguments"] or "{}")
                            except json.JSONDecodeError:
                                args = None
                            if not isinstance(args, dict):
                                args = None
                            t = tools.TOOLS.get(name)
                            yield {"type": "tool_start", "id": tc["id"], "tool": name,
                                   "label": t.label(args or {}) if t else name,
                                   "args": tools.redacted(name, args or {})}
                            if args is None:
                                result = tools.ToolResult(False, {"error": "Arguments were not valid JSON."}, "Bad arguments")
                                ms = attempts = 0
                            else:
                                result, ms, attempts = await tools.run_tool(ctx, name, args)
                            yield {"type": "tool_end", "id": tc["id"], "tool": name, "ok": result.ok,
                                   "summary": result.summary, "latency_ms": ms, "attempts": attempts}
                            spans.append({"kind": "tool", "name": name, "latency_ms": ms, "ok": result.ok,
                                          "attempts": attempts, "summary": result.summary})
                            if name == "search_policies" and ctx.policy_answers:
                                r = ctx.policy_answers[-1]
                                if r.retrieval:
                                    yield _retrieval_event(r)
                                if r.llm_call:
                                    spans.append({**_span_llm(0, r.llm_call), "name": "grounded answer"})
                        messages.append({"role": "tool", "tool_call_id": tc["id"],
                                         "content": json.dumps(result.data, default=str)})
                else:
                    # MAX_STEPS model steps without an answer: stop and hand over.
                    ticket = (await tools.create_ticket(ctx, f"Agent loop limit reached on: {user_text[:200]}")).data["ticket"]
                    final, outcome = ESCALATION_REPLY.format(ticket=ticket), "escalated"

                if ctx.tickets and outcome == "answered":
                    outcome = "escalated"
                await sessions.add_message(conn, sess.id, sess.turn, "assistant", final, channel)
                await sessions.save_state(conn, sess)
                await conn.commit()

        for i in range(0, len(words := final.split(" ")), 3):
            yield {"type": "token", "text": " ".join(words[i:i + 3]) + " "}
            await asyncio.sleep(0.02)
        sources = _sources(ctx)
        if sources:
            yield {"type": "token", "text": f"\n\nSources: {'; '.join(sources)}"}
    except llm.LLMUnavailable:
        yield {"type": "error", "message": "Our answer service is not responding right now. Please try again "
                                           "in a moment, or ask to be connected to a human agent."}
    except Exception as exc:  # never leave the stream hanging; surface, don't swallow
        yield {"type": "error", "message": f"Something went wrong ({type(exc).__name__}). Please try again."}
        raise
    finally:
        trace = _trace(started, spans, outcome, ctx)
        # Charged even when the turn rolled back (Stop, error): the model calls happened.
        budget.charge_later(ctx.session.id if ctx else None, trace["cost_usd"])
        yield trace
        yield {"type": "status", "step": "done", "detail": "Complete."}


def _retrieval_event(answer) -> dict:
    # answer_status/reason say what the answer step did after the gate, so a
    # decline can be told apart: model said not covered, or cited nothing.
    r = answer.retrieval
    return {"type": "retrieval", "decision": r.decision, "best_similarity": round(r.best_similarity, 3),
            "answer_status": answer.status, "reason": answer.reason,
            "thresholds": {"answer": config.RAG_ANSWER_THRESHOLD, "escalate": config.RAG_ESCALATE_THRESHOLD},
            "hits": [{"chunk_id": h.chunk_id, "title": h.title, "section": h.section,
                      "similarity": round(h.similarity, 3), "vector_rank": h.vector_rank,
                      "keyword_rank": h.keyword_rank} for h in r.hits]}


def _cited(ctx: tools.TurnContext | None) -> list:
    if not ctx:
        return []
    seen = {}
    for r in ctx.policy_answers:
        if r.status == "answered":
            for h in r.citations:
                seen.setdefault(h.chunk_id, h)
    return list(seen.values())


def _sources(ctx: tools.TurnContext | None) -> list[str]:
    return list(dict.fromkeys(f"{h.title} / {h.section}" for h in _cited(ctx)))


def _trace(started: float, spans: list[dict], outcome: str, ctx: tools.TurnContext | None) -> dict:
    llm_spans = [s for s in spans if s["kind"] == "llm"]
    tin = sum(s["tokens_in"] for s in llm_spans)
    tout = sum(s["tokens_out"] for s in llm_spans)
    models = list(dict.fromkeys(s["model"] for s in llm_spans))
    fell = [s for s in llm_spans if s["fell_back"]]
    embed = sum(r.retrieval.embed_cost_usd for r in (ctx.policy_answers if ctx else []) if r.retrieval)
    return {"type": "trace", "latency_ms": int((time.monotonic() - started) * 1000),
            "tokens": tin + tout, "tokens_in": tin, "tokens_out": tout,
            "cost_usd": round(sum(s["cost_usd"] for s in llm_spans) + embed, 6),
            "model": ", ".join(models) or None, "fell_back": bool(fell),
            "fallback_reason": "; ".join(s["note"] for s in fell if s["note"]),
            "outcome": outcome, "reason": "",
            "cited": [h.chunk_id for h in _cited(ctx)],
            "actions": ctx.actions_done if ctx else [], "tickets": ctx.tickets if ctx else [],
            "verified_customer_id": ctx.session.verified_customer_id if ctx else None,
            "spans": spans}
