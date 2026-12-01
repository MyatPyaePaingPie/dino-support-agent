"""Concurrent turns in one session must not act on stale state (no DB, no network)."""

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace

from app import agent, budget, llm, rag, sessions

SID = "11111111-2222-4333-8444-abcdefabcdef"


class _Conn:
    async def commit(self):
        pass


def _fake_backend(monkeypatch, store):
    """One in-memory session row; the model always tries a wrong name, then answers."""
    async def connect():
        @asynccontextmanager
        async def cm():
            yield _Conn()
        return cm()

    async def find(conn, session_id):
        return replace(store["row"])

    async def save_state(conn, s):
        store["row"] = replace(s)

    async def nothing(*a, **k):
        return []

    async def complete_tools(messages, tools):
        await asyncio.sleep(0.01)  # let the other turn run, as a real model call would
        call = llm.LLMCall("fake", 1, 1, 1, 0, 0.0)
        if messages[-1]["role"] == "tool":
            return {"role": "assistant", "content": "Those details did not match."}, call
        args = json.dumps({"customer_id": "C-1001", "name_or_email": "Wrong Name"})
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "verify_identity", "arguments": args}}]}, call

    monkeypatch.setattr(rag, "connect", connect)
    monkeypatch.setattr(sessions, "find", find)
    monkeypatch.setattr(sessions, "save_state", save_state)
    for name in ("history", "list_actions", "add_message"):
        monkeypatch.setattr(sessions, name, nothing)
    monkeypatch.setattr(llm, "complete_tools", complete_tools)
    monkeypatch.setattr(budget, "charge_later", lambda *a: None)


def test_parallel_wrong_names_all_count_toward_the_lockout(monkeypatch):
    store = {"row": sessions.Session(SID, 0, None, 0, None)}
    _fake_backend(monkeypatch, store)

    async def turn():
        events = [e async for e in agent.run_turn(SID, "I'm Wrong Name, C-1001")]
        assert not [e for e in events if e["type"] == "error"]

    async def five():
        await asyncio.gather(*(turn() for _ in range(5)))

    asyncio.run(five())
    assert store["row"].failed_verifications == 3  # three counted, then locked
    assert store["row"].turn == 5


def test_lock_ignores_how_the_session_id_is_written():
    assert sessions.lock(SID) is sessions.lock(SID.upper())
    assert sessions.lock(SID) is sessions.lock(SID.replace("-", ""))
