"""Session memory in Postgres, shared by chat and voice.

A session row holds the facts the agent must not lose between turns or
channels: who is verified, how many verification attempts failed, and an
action awaiting the customer's confirmation. Messages hold the visible
conversation (user and agent text, tagged with the channel it came from).
Actions record what the agent executed, so a shipment cannot be credited
twice.

Concurrency: one asyncio.Lock per session serialises turns, so two quick
messages cannot both read "not yet credited" and both issue a credit.
This holds for a single backend process (one Railway instance); several
instances would need a row lock (SELECT ... FOR UPDATE) instead.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import defaultdict
from dataclasses import dataclass

import psycopg
from psycopg.rows import dict_row

HISTORY_TURNS = 10  # user+agent message pairs replayed to the model

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id                    uuid PRIMARY KEY,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    turn                  integer NOT NULL DEFAULT 0,
    verified_customer_id  text,
    failed_verifications  integer NOT NULL DEFAULT 0,
    pending_action        jsonb
);
CREATE TABLE IF NOT EXISTS messages (
    id          bigserial PRIMARY KEY,
    session_id  uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    turn        integer NOT NULL,
    role        text NOT NULL CHECK (role IN ('user', 'assistant')),
    channel     text NOT NULL DEFAULT 'chat',
    content     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_session_idx ON messages (session_id, id);
CREATE TABLE IF NOT EXISTS actions (
    id           bigserial PRIMARY KEY,
    session_id   uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    customer_id  text NOT NULL,
    shipment_id  text,
    kind         text NOT NULL,
    amount_usd   numeric,
    reference    text NOT NULL,
    detail       jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);
"""


@dataclass
class Session:
    id: str
    turn: int
    verified_customer_id: str | None
    failed_verifications: int
    pending_action: dict | None


_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def lock(session_id: str) -> asyncio.Lock:
    # One lock per session however the client writes the UUID (case, dashes).
    return _locks[_valid_uuid(session_id) or session_id]


async def ensure_schema(conn: psycopg.AsyncConnection) -> None:
    await conn.execute(SCHEMA)
    await conn.commit()


def _valid_uuid(value: str | None) -> str | None:
    try:
        return str(uuid.UUID(value)) if value else None
    except ValueError:
        return None


async def load_or_create(conn: psycopg.AsyncConnection, session_id: str | None) -> Session:
    """Load the session, or start a new one when the id is missing or unknown.

    The server issues session ids; a client cannot pick one that exists
    for someone else except by guessing a random UUID.
    """
    existing = await find(conn, session_id)
    if existing:
        return existing
    sid = str(uuid.uuid4())
    await conn.execute("INSERT INTO sessions (id) VALUES (%s)", (sid,))
    return Session(sid, 0, None, 0, None)


async def find(conn: psycopg.AsyncConnection, session_id: str | None) -> Session | None:
    """Load an existing session; None if the id is malformed or unknown (never creates one)."""
    sid = _valid_uuid(session_id)
    if not sid:
        return None
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SELECT * FROM sessions WHERE id = %s", (sid,))
        row = await cur.fetchone()
    if not row:
        return None
    return Session(str(row["id"]), row["turn"], row["verified_customer_id"],
                   row["failed_verifications"], row["pending_action"])


async def save_state(conn: psycopg.AsyncConnection, s: Session) -> None:
    await conn.execute(
        """UPDATE sessions SET turn = %s, verified_customer_id = %s, failed_verifications = %s,
                  pending_action = %s, updated_at = now() WHERE id = %s""",
        (s.turn, s.verified_customer_id, s.failed_verifications,
         None if s.pending_action is None else json.dumps(s.pending_action), s.id))


async def history(conn: psycopg.AsyncConnection, session_id: str) -> list[dict]:
    """The last HISTORY_TURNS exchanges, oldest first, as chat messages."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """SELECT role, content FROM (
                   SELECT id, role, content FROM messages WHERE session_id = %s
                   ORDER BY id DESC LIMIT %s) recent ORDER BY id""",
            (session_id, HISTORY_TURNS * 2))
        return [{"role": r["role"], "content": r["content"]} for r in await cur.fetchall()]


async def transcript(conn: psycopg.AsyncConnection, session_id: str | None) -> dict | None:
    """The whole visible conversation, for restoring the chat after a reload."""
    sid = _valid_uuid(session_id)
    if not sid:
        return None
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute("SELECT verified_customer_id FROM sessions WHERE id = %s", (sid,))
        row = await cur.fetchone()
        if not row:
            return None
        await cur.execute("SELECT role, channel, content FROM messages WHERE session_id = %s ORDER BY id", (sid,))
        return {"session_id": sid, "verified_customer_id": row["verified_customer_id"],
                "messages": await cur.fetchall()}


async def add_message(conn: psycopg.AsyncConnection, session_id: str, turn: int,
                      role: str, content: str, channel: str = "chat") -> None:
    await conn.execute(
        "INSERT INTO messages (session_id, turn, role, channel, content) VALUES (%s, %s, %s, %s, %s)",
        (session_id, turn, role, channel, content))


async def find_action(conn: psycopg.AsyncConnection, session_id: str, kind: str,
                      shipment_id: str | None, customer_id: str) -> dict | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """SELECT kind, shipment_id, amount_usd, reference FROM actions
               WHERE session_id = %s AND kind = %s AND shipment_id IS NOT DISTINCT FROM %s
                 AND customer_id = %s""",
            (session_id, kind, shipment_id, customer_id))
        return await cur.fetchone()


async def list_actions(conn: psycopg.AsyncConnection, session_id: str) -> list[dict]:
    """Every action executed in this session, oldest first."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """SELECT kind, shipment_id, amount_usd, reference FROM actions
               WHERE session_id = %s ORDER BY id""", (session_id,))
        return await cur.fetchall()


async def record_action(conn: psycopg.AsyncConnection, session_id: str, customer_id: str,
                        shipment_id: str | None, kind: str, amount_usd: float | None,
                        reference: str, detail: dict) -> None:
    await conn.execute(
        """INSERT INTO actions (session_id, customer_id, shipment_id, kind, amount_usd, reference, detail)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (session_id, customer_id, shipment_id, kind, amount_usd, reference, json.dumps(detail)))
