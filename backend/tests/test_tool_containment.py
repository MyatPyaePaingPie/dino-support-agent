"""A broken tool must not crash the turn, and a pending action must stay with its customer."""

import asyncio
from dataclasses import replace

import openai
import psycopg
import pytest
from pydantic import ValidationError

from app import agent, main, sessions, tools

SID = "11111111-2222-4333-8444-abcdefabcdef"


def _ctx(verified="C-1004", turn=1):
    return tools.TurnContext(None, sessions.Session(SID, turn, verified, 0, None))


def _call(ctx, name, **args):
    return asyncio.run(tools.run_tool(ctx, name, args))


def _swap(monkeypatch, name, fn):
    monkeypatch.setitem(tools.TOOLS, name, replace(tools.TOOLS[name], fn=fn))


def _fake_actions(monkeypatch):
    done = []

    async def find(conn, sid, kind, shipment_id, customer_id):
        return next(({"reference": a[4]} for a in done if a[:3] == (kind, shipment_id, customer_id)), None)

    async def record(conn, sid, customer_id, shipment_id, kind, amount, reference, detail):
        done.append((kind, shipment_id, customer_id, amount, reference))

    monkeypatch.setattr(sessions, "find_action", find)
    monkeypatch.setattr(sessions, "record_action", record)
    return done


def test_unexpected_exception_becomes_an_error_result(monkeypatch):
    async def boom(ctx):
        raise KeyError("bug")
    _swap(monkeypatch, "list_shipments", boom)
    r, _, attempts = _call(_ctx(), "list_shipments")
    assert not r.ok and "not responding" in r.data["error"] and attempts == 1


def test_embedding_outage_is_retried_once_then_explained(monkeypatch):
    async def down(ctx, question):
        raise openai.APIConnectionError.__new__(openai.APIConnectionError)  # the httpx types vary by version
    _swap(monkeypatch, "search_policies", down)
    r, _, attempts = _call(_ctx(), "search_policies", question="x")
    assert not r.ok and attempts == 2


def test_wrong_argument_type_is_contained():
    r, _, _ = _call(_ctx(), "track_shipment", shipment_id=50001)
    assert not r.ok


def test_database_errors_still_roll_the_turn_back(monkeypatch):
    async def db(ctx):
        raise psycopg.OperationalError("gone")
    _swap(monkeypatch, "list_shipments", db)
    with pytest.raises(psycopg.OperationalError):
        _call(_ctx(), "list_shipments")


def test_pending_action_is_dropped_when_another_customer_verifies(monkeypatch):
    done = _fake_actions(monkeypatch)
    ctx = _ctx("C-1001")
    _call(ctx, "execute_action", action="cancel_contract")
    ctx.session.turn += 1
    _call(ctx, "verify_identity", customer_id="C-1005", name_or_email="Sam Okafor")
    r, _, _ = _call(ctx, "confirm_action")
    assert not r.data.get("done") and done == []


def test_pending_action_survives_verifying_as_the_same_customer_again(monkeypatch):
    done = _fake_actions(monkeypatch)
    ctx = _ctx("C-1001")
    _call(ctx, "execute_action", action="cancel_contract")
    ctx.session.turn += 1
    _call(ctx, "verify_identity", customer_id="C-1001", name_or_email="Ava Chen")
    _call(ctx, "confirm_action")
    assert len(done) == 1


def test_contract_cancels_once_but_bookings_repeat(monkeypatch):
    done = _fake_actions(monkeypatch)
    ctx = _ctx()
    booking = {"action": "book_shipment", "species": "Triceratops", "stage": "egg"}
    for args in ({"action": "cancel_contract"}, {"action": "cancel_contract"}, booking, booking):
        _call(ctx, "execute_action", **args)
        ctx.session.turn += 1
        _call(ctx, "confirm_action")
    assert [a[0] for a in done] == ["cancel_contract", "book_shipment", "book_shipment"]


def test_messages_drop_characters_postgres_cannot_store():
    assert main.ChatRequest(message="a\x00b\ud83ec").message == "abc"
    with pytest.raises(ValidationError):
        main.ChatRequest(message="\x00")


def _checked(reply, *history, ctx=None):
    ctx = ctx or _ctx()
    messages = [{"role": "assistant", "content": h} for h in history]
    return asyncio.run(agent._real_references(reply, ctx, messages, "help")), ctx


def test_invented_ticket_becomes_a_real_one():
    reply, ctx = _checked("Your ticket number is T-3A9C1D.")
    assert "T-3A9C1D" not in reply and ctx.tickets == [reply[-9:-1]]


def test_invented_action_reference_is_withdrawn():
    reply, ctx = _checked("Your credit CR-ABCDEF is done.")
    assert reply == agent.NO_REFERENCE_REPLY and not ctx.tickets


def test_real_references_and_shipment_ids_pass_through():
    text = "CR-80312B is done for DD-50001, customer C-1001."
    reply, _ = _checked(text, "tool said CR-80312B")
    assert reply == text
