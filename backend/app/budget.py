"""Cost guards: per-IP rate limits, a per-session budget, and a daily spend cap.

The OpenAI key has a hard $25 cap and the demo URL is public, so three
layers, each for a different abuse:

  rate limit     per client IP, in memory: a script hammering /chat or
                 minting voice calls is refused with 429 before any model call.
  session budget per conversation, in Postgres: one endless conversation
                 cannot spend more than SESSION_BUDGET_USD.
  daily cap      across everyone, in Postgres: the backstop. Past
                 DAILY_BUDGET_USD the agent stops answering until tomorrow (UTC).

What is charged: the cost the trace already computes for every chat turn
(model steps, embeddings, grounded answers). Voice usage is reported by the
browser, which could lie, so each voice call RESERVES VOICE_CALL_RESERVE_USD
(about a full-length call) when its key is minted, and tool calls during the
call are charged on top. Transcription is not metered; the reserve covers it.

Single backend process (see sessions.py), so the in-memory rate limiter is
exact; several instances would need it in Redis or Postgres.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque

from . import config, rag

log = logging.getLogger(__name__)

SCHEMA = """
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS cost_usd numeric NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS voice_calls integer NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS daily_spend (
    day   date PRIMARY KEY,
    usd   numeric NOT NULL DEFAULT 0
);
"""

# --- rate limit -------------------------------------------------------------

_hits: defaultdict[tuple[str, str], deque[float]] = defaultdict(deque)


def rate_limited(ip: str, kind: str, limit: int, window_s: float) -> bool:
    """Sliding window: True if this request is over `limit` per `window_s` for this IP."""
    now = time.monotonic()
    q = _hits[(kind, ip)]
    while q and now - q[0] > window_s:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False


def client_ip(headers, fallback: str | None) -> str:
    """The caller's IP. Railway's proxy puts it first in X-Forwarded-For.

    A client can prepend fake entries, so this is a speed bump, not identity;
    the daily cap is what actually protects the key.
    """
    fwd = headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or fallback or "unknown"


# --- budgets ----------------------------------------------------------------

DAILY_MESSAGE = ("Our assistant has reached its daily usage limit, so it is paused until tomorrow. "
                 "Please email support or try again later.")
SESSION_MESSAGE = ("This conversation has reached its length limit. Please start a new conversation "
                   "to keep going.")
VOICE_CALLS_MESSAGE = ("This conversation has used its voice calls. You can keep typing, or start a new "
                       "conversation.")


async def ensure_schema(conn) -> None:
    await conn.execute(SCHEMA)
    await conn.commit()


async def check(session_id: str | None, voice: bool = False) -> str | None:
    """None if this request may spend money, else the message to show the customer."""
    reserve = config.VOICE_CALL_RESERVE_USD if voice else 0.0
    async with await rag.connect() as conn:
        row = await (await conn.execute(
            "SELECT usd FROM daily_spend WHERE day = (now() AT TIME ZONE 'utc')::date")).fetchone()
        if row and float(row[0]) + reserve >= config.DAILY_BUDGET_USD:
            return DAILY_MESSAGE
        if session_id:
            try:
                row = await (await conn.execute(
                    "SELECT cost_usd, voice_calls FROM sessions WHERE id = %s", (session_id,))).fetchone()
            except Exception:  # malformed id: the agent will start a fresh session anyway
                row = None
            if row:
                if float(row[0]) + reserve >= config.SESSION_BUDGET_USD:
                    return SESSION_MESSAGE
                if voice and row[1] >= config.VOICE_CALLS_PER_SESSION:
                    return VOICE_CALLS_MESSAGE
    return None


async def charge(session_id: str | None, usd: float, voice_call: bool = False) -> None:
    """Add spend to the session and to today's total. Never raises (best effort, logged)."""
    if usd <= 0 and not voice_call:
        return
    try:
        async with await rag.connect() as conn:
            await conn.execute(
                """INSERT INTO daily_spend (day, usd) VALUES ((now() AT TIME ZONE 'utc')::date, %s)
                   ON CONFLICT (day) DO UPDATE SET usd = daily_spend.usd + EXCLUDED.usd""", (usd,))
            if session_id:
                await conn.execute(
                    "UPDATE sessions SET cost_usd = cost_usd + %s, voice_calls = voice_calls + %s WHERE id = %s",
                    (usd, 1 if voice_call else 0, session_id))
            await conn.commit()
    except Exception:
        log.exception("could not record spend of $%.6f for session %s", usd, session_id)


_pending: set[asyncio.Task] = set()


def charge_later(session_id: str | None, usd: float) -> None:
    """Charge from a place that may be cancelled (a chat stream the customer stopped).

    The model calls already cost money even if the turn rolled back, so the
    charge runs as its own task that cancellation of the stream cannot reach.
    """
    task = asyncio.create_task(charge(session_id, usd))
    _pending.add(task)  # keep a reference so the task is not garbage-collected mid-flight
    task.add_done_callback(_pending.discard)
