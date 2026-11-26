"""Unit tests for the eligibility guards in app/tools.py.

Pure functions over the seed data: no LLM, no database, milliseconds.
Expected outcomes are the demo scenarios in data/README.md.
"""

import asyncio
from datetime import timedelta

import pytest

from app import data, sessions, tools

NOW = data.LOADED_AT


def c(cid):
    return data.customer(cid)


def s(sid):
    return data.shipment(sid)


def test_late_credit_hatchling_outside_window():
    d = tools.late_credit(c("C-1001"), s("DD-50001"), NOW)
    assert d.eligible and d.amount_usd == 180 and d.detail["transit_hours"] == 30.0


def test_late_credit_declared_disruption_excluded():
    d = tools.late_credit(c("C-1001"), s("DD-50002"), NOW)
    assert not d.eligible and "disruption" in d.reason


def test_late_credit_basic_tier_not_covered():
    assert not tools.late_credit(c("C-1002"), s("DD-50005"), NOW).eligible


def test_late_credit_eggs_never_covered_even_on_a_covered_tier():
    # the seed data has no egg on Breeder Pro, so make DD-50001 (late, Breeder Pro) an egg
    egg = data.Shipment(**{**s("DD-50001").__dict__, "stage": "egg"})
    assert "Egg" in tools.late_credit(c("C-1001"), egg, NOW).reason


def test_late_credit_juvenile_inside_window_with_six_hour_feeds():
    # 30 h against 36 h, and feeds exactly 6 h apart (the limit is MORE than 6)
    d = tools.late_credit(c("C-1004"), s("DD-50007"), s("DD-50007").delivered_at + timedelta(days=1))
    assert not d.eligible and d.detail["longest_feeding_gap_hours"] == 6.0


def test_late_credit_request_window_14_days():
    later = s("DD-50001").delivered_at + timedelta(days=15)
    assert "14 days" in tools.late_credit(c("C-1001"), s("DD-50001"), later).reason


def test_damage_inside_48h_pays_value_plus_fee():
    d = tools.damage_claim(c("C-1002"), s("DD-50003"), NOW, illness_with_vet_report=False)
    assert d.eligible and d.amount_usd == 350 + 60


def test_damage_outside_48h_declined():
    assert not tools.damage_claim(c("C-1002"), s("DD-50004"), NOW, False).eligible


def test_illness_with_vet_report_extends_to_14_days():
    assert tools.damage_claim(c("C-1002"), s("DD-50004"), NOW, illness_with_vet_report=True).eligible


def test_claim_capped_at_tier_limit():
    big = s("DD-50006")  # $18,000 declared; pretend it was delivered just now to a Basic account
    fake = data.Shipment(**{**big.__dict__, "status": "delivered", "delivered_at": NOW})
    d = tools.damage_claim(c("C-1002"), fake, NOW, False)
    assert d.detail["claim_payout_usd"] == 500


def test_booking_refused_when_past_due():
    assert "past due" in tools.booking(c("C-1003"), "Velociraptor", "hatchling").reason


@pytest.mark.parametrize("cid,species,stage,ok", [
    ("C-1002", "Triceratops", "hatchling", True),    # Basic: herbivore hatchling
    ("C-1002", "Triceratops", "juvenile", False),    # Basic: no juveniles
    ("C-1002", "Velociraptor", "egg", False),        # Basic: no carnivores
    ("C-1001", "Velociraptor", "egg", False),        # Breeder Pro without a carnivore permit
    ("C-1001", "Pteranodon", "egg", False),          # large flyers: Park & Zoo only
    ("C-1004", "Pteranodon", "hatchling", True),     # Park & Zoo with a Large Flyer Permit
    ("C-1001", "Housecat", "juvenile", False),       # not a species we ship
])
def test_booking_matrix(cid, species, stage, ok):
    assert tools.booking(c(cid), species, stage).eligible is ok


def test_cancellation_late_notice_has_fee():
    d = tools.cancellation(c("C-1004"), NOW)  # ends in 18 days, under the 30-day notice
    assert d.eligible and "late-cancellation fee" in d.reason


def test_redirect_blocked_once_out_for_delivery():
    assert not tools.redirect(s("DD-50001"), "New Nest Road").eligible
    assert tools.redirect(s("DD-50006"), "New Nest Road").eligible


def _ctx():
    return tools.TurnContext(conn=None, session=sessions.Session("x", 1, None, 0, None))


def test_verification_never_says_which_detail_failed_and_locks_after_three():
    ctx = _ctx()
    for _ in range(3):
        r = asyncio.run(tools.verify_identity(ctx, "C-1002", "Mark Webb"))
        assert not r.ok and "name" not in r.data["message"].lower().replace("do not say which detail", "")
    r = asyncio.run(tools.verify_identity(ctx, "C-1002", "Marcus Webb"))  # right details, too late
    assert r.data.get("locked") and ctx.session.verified_customer_id is None


def test_verification_accepts_email_case_insensitive():
    ctx = _ctx()
    assert asyncio.run(tools.verify_identity(ctx, "c-1002", "MARCUS.WEBB@example.com")).ok


def test_other_customers_shipment_looks_missing():
    ctx = _ctx()
    asyncio.run(tools.verify_identity(ctx, "C-1002", "Marcus Webb"))
    r = asyncio.run(tools.track_shipment(ctx, "DD-50001"))  # belongs to C-1001
    assert not r.ok and r.data["error"] == tools.NOT_ON_ACCOUNT


def test_confirm_in_same_turn_is_blocked():
    ctx = _ctx()
    ctx.session.verified_customer_id = "C-1001"
    ctx.session.pending_action = {"action": "issue_late_credit", "shipment_id": "DD-50001", "args": {},
                                  "proposed_turn": 1, "summary": "x", "amount_usd": 180}
    r = asyncio.run(tools.confirm_action(ctx))
    assert not r.ok and "not confirmed" in r.data["error"]


def test_account_tools_refuse_before_verification():
    r, _, _ = asyncio.run(tools.run_tool(_ctx(), "track_shipment", {"shipment_id": "DD-50001"}))
    assert not r.ok and "not verified" in r.data["error"]
