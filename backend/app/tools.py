"""The agent's tools, and the guards that make them safe to hand to an LLM.

Design rule: the model may ASK for anything; the tool DECIDES. Every check
that protects the customer or the company lives here in code, never only in
the prompt:

  - account tools refuse until verify_identity succeeded this session;
  - verification locks after 3 failures and never says which detail was wrong;
  - another customer's shipment looks exactly like a nonexistent one;
  - eligibility (credits, claims, bookings, cancellations) is computed from
    the record, not taken from the model's reasoning;
  - an action runs only via confirm_action, in a LATER turn than the one
    that proposed it, so the customer has to say yes in their own message;
  - each shipment gets at most one action of each kind per session, and a
    contract is cancelled at most once;
  - a pending action belongs to the customer who proposed it.

The rules mirror data/seed_policies/; each check names its policy section.
The policy text explains, the code enforces. In a real company the rules
engine would be the source of truth and the policy text generated from it.

Demo trade-off: duplicate protection is per session (not global), so a
reviewer can replay a scenario in a fresh conversation.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import psycopg

from . import config, data, grounding, llm, sessions

log = logging.getLogger(__name__)

# --- policy constants (data/seed_policies) ---------------------------------

GUARANTEE_TIERS = {"Breeder Pro", "Park & Zoo"}            # on-time-guarantee: covered
FEEDING_WINDOW_H = {("hatchling", "herbivore"): 24,          # on-time-guarantee: windows
                    ("hatchling", "carnivore"): 18}
JUVENILE_WINDOW_H = 36
JUVENILE_FEEDING_GAP_H = 6                                    # on-time-guarantee: juvenile feeding
CREDIT_REQUEST_WINDOW_H = 14 * 24                             # on-time-guarantee: how to request
DAMAGE_REPORT_WINDOW_H = 48                                   # damaged-and-lost: reporting damage
ILLNESS_REPORT_WINDOW_H = 14 * 24                             # damaged-and-lost: illness
CLAIM_LIMIT_USD = {"Basic": 500, "Breeder Pro": 5000, "Park & Zoo": 50000}
REDELIVERY_FEE_USD = {"Basic": 40}                            # redelivery: free on other tiers
CONTRACT_NOTICE_DAYS = 30                                     # contracts: renewal notice
MAX_FAILED_VERIFICATIONS = 3                                  # account-verification

CARNIVORES = {"velociraptor", "tyrannosaurus", "allosaurus", "deinonychus"}
HERBIVORES = {"triceratops", "stegosaurus", "ankylosaurus", "parasaurolophus",
              "maiasaura", "iguanodon", "brachiosaurus"}
LARGE_FLYERS = {"pteranodon", "quetzalcoatlus"}

TOOL_TIMEOUT_S = {"search_policies": 45.0}
DEFAULT_TOOL_TIMEOUT_S = 8.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ref(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(3).upper()}"


# --- turn context -----------------------------------------------------------

@dataclass
class TurnContext:
    conn: psycopg.AsyncConnection
    session: sessions.Session
    policy_answers: list[grounding.GroundedAnswer] = field(default_factory=list)
    actions_done: list[dict] = field(default_factory=list)
    tickets: list[str] = field(default_factory=list)


@dataclass
class ToolResult:
    ok: bool
    data: dict
    summary: str  # one line for the step timeline


class ToolError(Exception):
    """A tool failed in a way worth one retry (simulated outage, timeout)."""


@dataclass
class Decision:
    eligible: bool
    reason: str
    amount_usd: float | None = None
    detail: dict = field(default_factory=dict)


# --- pure eligibility rules (no I/O; unit-testable) -------------------------

def late_credit(c: data.Customer, s: data.Shipment, now: datetime) -> Decision:
    if c.tier not in GUARANTEE_TIERS:
        return Decision(False, f"{c.tier} shipments are not covered by the on-time guarantee.")
    if s.stage == "egg":
        return Decision(False, "Egg shipments are not covered by the on-time guarantee on any tier.")
    if s.delivered_at is None:
        return Decision(False, f"{s.shipment_id} has not been delivered yet, so lateness cannot be assessed.")
    since = s.hours_since_delivery(now)
    if since > CREDIT_REQUEST_WINDOW_H:
        return Decision(False, f"Credits must be requested within 14 days of delivery; "
                               f"{s.shipment_id} was delivered {since / 24:.0f} days ago.")
    transit = s.transit_hours
    window = JUVENILE_WINDOW_H if s.stage == "juvenile" else FEEDING_WINDOW_H[(s.stage, s.diet)]
    late = transit > window
    gap = None
    if s.stage == "juvenile":
        feeds = s.feeding_times + [s.delivered_at]
        gap = max((b - a).total_seconds() / 3600 for a, b in zip(feeds, feeds[1:])) if len(feeds) > 1 else None
    missed_feeding = gap is not None and gap > JUVENILE_FEEDING_GAP_H
    detail = {"transit_hours": round(transit, 1), "feeding_window_hours": window,
              "longest_feeding_gap_hours": None if gap is None else round(gap, 1)}
    if missed_feeding:  # a declared disruption does not excuse a missed feeding
        return Decision(True, f"The feeding log shows a {gap:.1f}-hour gap, over the 6-hour limit.",
                        s.shipping_fee_usd, detail)
    if not late:
        return Decision(False, f"It arrived in {transit:.1f} hours, inside its {window}-hour feeding window.",
                        detail=detail)
    if s.disruption and s.disruption.get("declared"):
        return Decision(False, f"It was late ({transit:.1f} h against {window} h), but the delay came from a "
                               f"declared disruption event ({s.disruption['event']}), which the on-time "
                               f"guarantee excludes.", detail=detail)
    return Decision(True, f"It arrived after {transit:.1f} hours against a {window}-hour feeding window.",
                    s.shipping_fee_usd, detail)


def damage_claim(c: data.Customer, s: data.Shipment, now: datetime, illness_with_vet_report: bool) -> Decision:
    if s.delivered_at is None:
        return Decision(False, f"{s.shipment_id} has not been delivered yet. Damage claims are made after delivery.")
    since = s.hours_since_delivery(now)
    limit = ILLNESS_REPORT_WINDOW_H if illness_with_vet_report else DAMAGE_REPORT_WINDOW_H
    if since > limit:
        why = ("illness claims with a veterinarian's report must be made within 14 days of delivery"
               if illness_with_vet_report else
               "damage must be reported within 48 hours of delivery (14 days only for an illness "
               "backed by a licensed veterinarian's report showing it was contracted in transit)")
        return Decision(False, f"It was delivered {since:.0f} hours ago, and {why}.")
    cap = CLAIM_LIMIT_USD[c.tier]
    payout = min(s.declared_value_usd, cap)
    return Decision(True, f"Reported {since:.0f} hours after delivery, inside the window. Pays the declared "
                          f"value ${s.declared_value_usd:,.0f} (tier limit ${cap:,.0f}) plus a refund of the "
                          f"${s.shipping_fee_usd:,.0f} shipping fee, after review within 3 business days.",
                    payout + s.shipping_fee_usd,
                    {"claim_payout_usd": payout, "shipping_fee_refund_usd": s.shipping_fee_usd})


def investigation(s: data.Shipment) -> Decision:
    if s.status != "delivered":
        return Decision(False, f"{s.shipment_id} is not marked delivered (status: {s.status}); "
                               f"track it instead, or report it missing after 72 hours without a scan.")
    return Decision(True, "Marked delivered but not received: the investigation checks the handler's delivery "
                          "photo and location record, takes up to 5 business days, and no refund or claim is "
                          "paid until it is complete.")


def redirect(s: data.Shipment, new_address: str | None) -> Decision:
    if not new_address:
        return Decision(False, "A new delivery address is needed to redirect a shipment.")
    if s.status != "in_transit":
        return Decision(False, f"{s.shipment_id} is {s.status.replace('_', ' ')}, so it can no longer be redirected.")
    if s.out_for_delivery:
        return Decision(False, f"{s.shipment_id} is already out for delivery and can no longer be redirected.")
    return Decision(True, f"Free redirect to {new_address}. The new address must be able to house a {s.species}.",
                    0.0, {"new_address": new_address})


def redelivery(c: data.Customer, s: data.Shipment) -> Decision:
    if s.status != "held_at_depot":
        return Decision(False, f"Redelivery is for a shipment held at a Nest Depot after a failed delivery "
                               f"attempt; {s.shipment_id} is {s.status.replace('_', ' ')}.")
    fee = REDELIVERY_FEE_USD.get(c.tier, 0)
    return Decision(True, f"Redelivery on the next available day, {'$' + str(fee) if fee else 'free'} "
                          f"on {c.tier}.", float(fee))


def booking(c: data.Customer, species: str | None, stage: str | None) -> Decision:
    if c.contract_status == "past_due":
        return Decision(False, "The account is past due: it can track shipments but cannot book new ones until "
                               "the overdue invoice is paid. Booking returns within 1 business day of payment.")
    sp = (species or "").strip().lower()
    st = (stage or "").strip().lower()
    if st not in {"egg", "hatchling", "juvenile"}:
        return Decision(False, "Bookings here cover eggs, hatchlings, and juveniles; please say which.")
    if sp in CARNIVORES:
        if c.tier == "Basic":
            return Decision(False, "Basic accounts cannot ship carnivores of any age.")
        if "Carnivore Handler Permit" not in c.permits:
            return Decision(False, "Carnivores need a Carnivore Handler Permit on file, and this account has none.")
    elif sp in LARGE_FLYERS:
        if c.tier != "Park & Zoo":
            return Decision(False, "Large flying reptiles can be shipped on Park & Zoo only.")
        if "Large Flyer Permit" not in c.permits:
            return Decision(False, "Large flying reptiles need a Large Flyer Permit on file, and this account has none.")
    elif sp in HERBIVORES:
        if c.tier == "Basic" and st == "juvenile":
            return Decision(False, "Basic accounts can ship herbivore eggs and hatchlings only, not juveniles.")
    else:
        return Decision(False, f"'{species}' is not a species we can book here; the shipping team confirms "
                               f"unlisted species before booking.")
    return Decision(True, f"A {species.strip().title()} {st} can be booked on {c.tier}.", None,
                    {"species": species.strip().title(), "stage": st})


def cancellation(c: data.Customer, now: datetime) -> Decision:
    if c.tier == "Basic":
        return Decision(False, "Basic has no subscription or contract to cancel.")
    if c.tier == "Breeder Pro":
        return Decision(True, "Breeder Pro can be cancelled any time, effective at the end of the billing month, "
                              "with no fee.", 0.0)
    days_left = (c.contract_ends_at - now).total_seconds() / 86400
    if days_left >= CONTRACT_NOTICE_DAYS:
        return Decision(True, f"The contract ends in {days_left:.0f} days, so notice is in time: it ends at the "
                              f"end of the term with no cancellation fee.", 0.0, {"days_to_renewal": round(days_left)})
    return Decision(True, f"The contract ends in {days_left:.0f} days, past the 30-day notice deadline. It can "
                          f"still be cancelled at the end of the term, with a late-cancellation fee of one month "
                          f"of contract fees (one twelfth of the annual value) on the final invoice.",
                    None, {"days_to_renewal": round(days_left), "late_cancellation_fee": "one month of contract fees"})


ACTIONS = {
    # kind: (needs a shipment, reference prefix, human label)
    "issue_late_credit": (True, "CR", "late-delivery credit"),
    "file_damage_claim": (True, "CL", "damage claim"),
    "open_investigation": (True, "INV", "delivery investigation"),
    "redirect_shipment": (True, "RD", "redirect"),
    "schedule_redelivery": (True, "RL", "redelivery"),
    "book_shipment": (False, "BK", "new booking"),
    "cancel_contract": (False, "CX", "cancellation"),
}
REPEATABLE = {"book_shipment"}  # every other kind happens once per shipment (or per account)


def decide(kind: str, c: data.Customer, s: data.Shipment | None, args: dict, now: datetime) -> Decision:
    if kind == "issue_late_credit":
        return late_credit(c, s, now)
    if kind == "file_damage_claim":
        return damage_claim(c, s, now, bool(args.get("illness_with_vet_report")))
    if kind == "open_investigation":
        return investigation(s)
    if kind == "redirect_shipment":
        return redirect(s, args.get("new_address"))
    if kind == "schedule_redelivery":
        return redelivery(c, s)
    if kind == "book_shipment":
        return booking(c, args.get("species"), args.get("stage"))
    if kind == "cancel_contract":
        return cancellation(c, now)
    raise ValueError(kind)


# --- tool implementations ---------------------------------------------------

def _verified(ctx: TurnContext) -> data.Customer | None:
    cid = ctx.session.verified_customer_id
    return data.customer(cid) if cid else None


def _owned_shipment(ctx: TurnContext, shipment_id: str | None) -> data.Shipment | None:
    """The shipment if it exists AND belongs to the verified customer.

    Someone else's shipment is reported exactly like a missing one, so the
    tool cannot be used to probe which shipment ids exist.
    """
    c = _verified(ctx)
    s = data.shipment(shipment_id or "")
    return s if s and c and s.customer_id == c.customer_id else None


NOT_ON_ACCOUNT = "No shipment with that id was found on this account."


async def verify_identity(ctx: TurnContext, customer_id: str, name_or_email: str) -> ToolResult:
    sess = ctx.session
    if sess.failed_verifications >= MAX_FAILED_VERIFICATIONS:
        return ToolResult(False, {"verified": False, "locked": True, "message":
                                  "Too many failed attempts in this conversation. Offer general help only; the "
                                  "customer can try again in a new conversation."}, "Verification locked")
    c = data.customer(customer_id or "")
    given = " ".join((name_or_email or "").lower().split())
    if c and given in {" ".join(c.name.lower().split()), c.email.lower()}:
        if sess.verified_customer_id != c.customer_id:
            sess.pending_action = None  # it belongs to whoever proposed it
        sess.verified_customer_id = c.customer_id
        return ToolResult(True, {"verified": True, "customer_id": c.customer_id, "name": c.name,
                                 "tier": c.tier}, f"Identity verified ({c.customer_id})")
    sess.failed_verifications += 1
    left = MAX_FAILED_VERIFICATIONS - sess.failed_verifications
    return ToolResult(False, {"verified": False, "attempts_left": left, "message":
                              "Verification failed. Do not say which detail was wrong."},
                      f"Verification failed ({left} attempt{'s' if left != 1 else ''} left)")


async def get_subscription_tier(ctx: TurnContext) -> ToolResult:
    c = _verified(ctx)
    return ToolResult(True, {"tier": c.tier, "organization": c.organization,
                             "permits_on_file": list(c.permits)}, f"Tier: {c.tier}")


async def get_contract_status(ctx: TurnContext) -> ToolResult:
    c = _verified(ctx)
    out: dict[str, Any] = {"tier": c.tier, "contract_type": c.contract_type, "status": c.contract_status}
    if c.contract_ends_at:
        out["ends_in_days"] = round((c.contract_ends_at - _now()).total_seconds() / 86400)
        out["ends_on"] = c.contract_ends_at.date().isoformat()
    if c.invoice_overdue_days:
        out["invoice_overdue_days"] = c.invoice_overdue_days
    return ToolResult(True, out, f"Contract: {c.contract_status.replace('_', ' ')}")


def _ago(t: datetime, now: datetime) -> str:
    h = (now - t).total_seconds() / 3600
    return f"{h:.0f} hours ago" if h < 48 else f"{h / 24:.1f} days ago"


async def list_shipments(ctx: TurnContext) -> ToolResult:
    c = _verified(ctx)
    items = [{"shipment_id": s.shipment_id, "species": s.species, "stage": s.stage,
              "status": s.status} for s in data.shipments_for(c.customer_id)]
    return ToolResult(True, {"shipments": items}, f"Found {len(items)} shipments")


async def track_shipment(ctx: TurnContext, shipment_id: str) -> ToolResult:
    s = _owned_shipment(ctx, shipment_id)
    if not s:
        return ToolResult(False, {"error": NOT_ON_ACCOUNT}, f"{shipment_id}: not on this account")
    now = _now()
    out = {"shipment_id": s.shipment_id, "species": s.species, "diet": s.diet, "stage": s.stage,
           "status": s.status, "origin": s.origin, "destination": s.destination,
           "declared_value_usd": s.declared_value_usd, "shipping_fee_usd": s.shipping_fee_usd,
           "dispatched": _ago(s.dispatched_at, now),
           "delivered": _ago(s.delivered_at, now) if s.delivered_at else None,
           "transit_hours": None if s.transit_hours is None else round(s.transit_hours, 1),
           "disruption": s.disruption,
           "events": [f"{_ago(e.at, now)}: {e.text}" for e in s.events]}
    return ToolResult(True, out, f"{s.shipment_id}: {s.status.replace('_', ' ')}")


async def search_policies(ctx: TurnContext, question: str) -> ToolResult:
    c = _verified(ctx)
    r = await grounding.answer_from_policies(ctx.conn, question, tier=c.tier if c else None)
    ctx.policy_answers.append(r)
    if r.status == "answered":
        return ToolResult(True, {"status": "answered", "answer": r.answer,
                                 "sources": [f"{h.title} / {h.section}" for h in r.citations]},
                          f"Policy found: {r.citations[0].title}")
    if r.status == "clarify":
        return ToolResult(True, {"status": "needs_clarification", "question_to_ask": r.answer},
                          "Policy unclear: needs a clarifying question")
    return ToolResult(True, {"status": "not_covered", "message":
                             "No Dino Deliveries policy covers this. Do not answer from general knowledge; "
                             "say so and offer to create a support ticket."}, "No policy covers this")


async def execute_action(ctx: TurnContext, action: str, shipment_id: str | None = None,
                         new_address: str | None = None, illness_with_vet_report: bool | None = None,
                         species: str | None = None, stage: str | None = None) -> ToolResult:
    """Check eligibility and PROPOSE an action. Nothing happens until confirm_action."""
    if action not in ACTIONS:
        return ToolResult(False, {"error": f"Unknown action {action!r}."}, "Unknown action")
    needs_shipment, _, label = ACTIONS[action]
    c = _verified(ctx)
    s = None
    if needs_shipment:
        s = _owned_shipment(ctx, shipment_id)
        if not s:
            return ToolResult(False, {"error": NOT_ON_ACCOUNT}, f"{shipment_id}: not on this account")
    target = f" for {s.shipment_id}" if s else ""
    if action not in REPEATABLE:
        prior = await sessions.find_action(ctx.conn, ctx.session.id, action, s.shipment_id if s else None,
                                           c.customer_id)
        if prior:
            return ToolResult(False, {"eligible": False, "reason":
                                      f"A {label} was already done{target} "
                                      f"(reference {prior['reference']})."}, f"Already done ({prior['reference']})")
    args = {"new_address": new_address, "illness_with_vet_report": illness_with_vet_report,
            "species": species, "stage": stage}
    d = decide(action, c, s, args, _now())
    if not d.eligible:
        ctx.session.pending_action = None
        return ToolResult(True, {"eligible": False, "reason": d.reason}, f"Not eligible: {label}{target}")
    ctx.session.pending_action = {"action": action, "shipment_id": s.shipment_id if s else None,
                                  "args": args, "proposed_turn": ctx.session.turn,
                                  "summary": f"{label}{target}", "amount_usd": d.amount_usd}
    return ToolResult(True, {"eligible": True, "needs_customer_confirmation": True, "reason": d.reason,
                             "amount_usd": d.amount_usd, **d.detail,
                             "next_step": "Describe this to the customer and ask them to confirm. Call "
                                          "confirm_action only after they say yes in their next message."},
                      f"Eligible: {label}{target}, awaiting confirmation")


async def confirm_action(ctx: TurnContext) -> ToolResult:
    """Run the pending action, re-checking everything at execution time."""
    sess = ctx.session
    p = sess.pending_action
    if not p:
        return ToolResult(False, {"error": "There is no proposed action to confirm. Call execute_action first."},
                          "Nothing to confirm")
    if p["proposed_turn"] >= sess.turn:
        return ToolResult(False, {"error": "The customer has not confirmed yet. Ask them, and call "
                                           "confirm_action only after they say yes in their next message."},
                          "Blocked: customer has not confirmed yet")
    c = _verified(ctx)
    s = _owned_shipment(ctx, p["shipment_id"]) if p["shipment_id"] else None
    if p["shipment_id"] and not s:
        sess.pending_action = None
        return ToolResult(False, {"error": NOT_ON_ACCOUNT}, "Shipment no longer on this account")
    if p["action"] not in REPEATABLE and await sessions.find_action(
            ctx.conn, sess.id, p["action"], p["shipment_id"], c.customer_id):
        sess.pending_action = None
        return ToolResult(False, {"error": "This was already done."}, "Already done")
    d = decide(p["action"], c, s, p["args"], _now())  # the world may have changed since the proposal
    if not d.eligible:
        sess.pending_action = None
        return ToolResult(True, {"done": False, "reason": d.reason}, "No longer eligible")
    _, prefix, label = ACTIONS[p["action"]]
    ref = _ref(prefix)
    await sessions.record_action(ctx.conn, sess.id, c.customer_id, p["shipment_id"], p["action"],
                                 d.amount_usd, ref, {"reason": d.reason, **d.detail})
    sess.pending_action = None
    done = {"done": True, "action": p["action"], "reference": ref, "amount_usd": d.amount_usd,
            "reason": d.reason, **d.detail}
    ctx.actions_done.append(done)
    return ToolResult(True, done, f"Done: {label} ({ref})")


async def create_ticket(ctx: TurnContext, summary: str) -> ToolResult:
    ref = _ref("T")
    ctx.tickets.append(ref)
    return ToolResult(True, {"ticket": ref, "message": "A human agent will follow up by email within the "
                                                       "customer's tier response time."}, f"Ticket {ref} created")


# --- registry ---------------------------------------------------------------

def _s(desc: str, nullable: bool = False) -> dict:
    return {"type": ["string", "null"] if nullable else "string", "description": desc}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: dict                     # JSON-schema properties (all required, strict mode)
    fn: Callable[..., Awaitable[ToolResult]]
    needs_verified: bool
    label: Callable[[dict], str]     # timeline text while running
    redact: tuple[str, ...] = ()     # args hidden from the trace (PII)


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("verify_identity", "Verify the customer. Needs their customer ID (starts with C-) and their full name "
         "or account email, exactly as they gave them.",
         {"customer_id": _s("Customer ID, e.g. C-1001"), "name_or_email": _s("Full name or email on the account")},
         verify_identity, False, lambda a: f"Verifying identity ({a.get('customer_id', '?')})",
         redact=("name_or_email",)),
    Tool("get_subscription_tier", "The verified customer's tier, organization, and permits on file.", {},
         get_subscription_tier, True, lambda a: "Checking subscription tier"),
    Tool("get_contract_status", "The verified customer's contract type, status, end date, and overdue invoices.",
         {}, get_contract_status, True, lambda a: "Checking contract status"),
    Tool("list_shipments", "List the verified customer's shipments (id, species, stage, status).", {},
         list_shipments, True, lambda a: "Listing shipments"),
    Tool("track_shipment", "Tracking details and event history for one of the verified customer's shipments.",
         {"shipment_id": _s("Shipment ID, e.g. DD-50001")},
         track_shipment, True, lambda a: f"Tracking {a.get('shipment_id', '?')}"),
    Tool("search_policies", "Search Dino Deliveries support policies and get a verified, cited answer. Use for "
         "ANY question about rules, fees, windows, coverage, tiers, species, or permits.",
         {"question": _s("The policy question, self-contained")},
         search_policies, False, lambda a: f"Searching policies: {str(a.get('question', ''))[:60]}"),
    Tool("execute_action", "Check eligibility for an action and propose it. Nothing is executed: if eligible, "
         "ask the customer to confirm, then call confirm_action in a later turn.",
         {"action": {"type": "string", "enum": list(ACTIONS), "description": "The action to propose"},
          "shipment_id": _s("Required for shipment actions", True),
          "new_address": _s("Only for redirect_shipment", True),
          "illness_with_vet_report": {"type": ["boolean", "null"], "description":
                                      "Only for file_damage_claim: true if the customer has a licensed vet "
                                      "report saying the illness was contracted in transit"},
          "species": _s("Only for book_shipment", True),
          "stage": _s("Only for book_shipment: egg, hatchling, or juvenile", True)},
         execute_action, True, lambda a: f"Checking eligibility: {str(a.get('action', '')).replace('_', ' ')}"
                                         f"{' for ' + a['shipment_id'] if a.get('shipment_id') else ''}"),
    Tool("confirm_action", "Execute the proposed action. Only after the customer said yes in a new message.", {},
         confirm_action, True, lambda a: "Executing confirmed action"),
    Tool("create_ticket", "Hand the conversation to a human agent with a short summary.",
         {"summary": _s("What the customer needs, in one or two sentences")},
         create_ticket, False, lambda a: "Creating a support ticket"),
]}


def openai_tools() -> list[dict]:
    return [{"type": "function", "function": {
        "name": t.name, "description": t.description, "strict": True,
        "parameters": {"type": "object", "properties": t.params,
                       "required": list(t.params), "additionalProperties": False}}}
        for t in TOOLS.values()]


def redacted(name: str, args: dict) -> dict:
    t = TOOLS.get(name)
    return {k: ("[redacted]" if t and k in t.redact else v) for k, v in args.items()}


async def run_tool(ctx: TurnContext, name: str, args: dict) -> tuple[ToolResult, int, int]:
    """Run one tool with its guard, a timeout, and one retry.

    Returns (result, latency_ms, attempts). A failure becomes an error result
    the model can explain, so one broken tool cannot crash the turn. Database
    errors are the exception: the transaction is no longer usable, so they
    propagate and the whole turn rolls back.
    """
    t = TOOLS.get(name)
    if t is None:
        return ToolResult(False, {"error": f"No tool named {name!r}."}, f"Unknown tool {name}"), 0, 0
    if t.needs_verified and not _verified(ctx):
        return (ToolResult(False, {"error": "Identity not verified. Ask for the customer ID and the full name "
                                            "or email on the account, then call verify_identity."},
                           "Blocked: identity not verified"), 0, 0)
    started = time.monotonic()
    timeout = TOOL_TIMEOUT_S.get(name, DEFAULT_TOOL_TIMEOUT_S)
    last = ""
    for attempt in (1, 2):
        try:
            if config.SIMULATE_TOOL_FAILURE and attempt == 1 and name != "search_policies":
                raise ToolError("simulated outage")
            result = await asyncio.wait_for(t.fn(ctx, **args), timeout)
            return result, int((time.monotonic() - started) * 1000), attempt
        except (ToolError, asyncio.TimeoutError, *llm.TRANSIENT) as exc:
            last = type(exc).__name__ if not str(exc) else str(exc)
            continue
        except TypeError as exc:  # the model sent arguments the tool does not take
            return (ToolResult(False, {"error": f"Bad arguments: {exc}"}, f"{name}: bad arguments"),
                    int((time.monotonic() - started) * 1000), attempt)
        except psycopg.Error:
            raise
        except Exception as exc:  # a bug or a hard outage: no retry, but log it and tell the model
            log.exception("tool %s failed", name)
            last = type(exc).__name__
            break
    return (ToolResult(False, {"error": f"The {name} service is not responding right now ({last}). Tell the "
                                        f"customer and offer to create a support ticket."},
                       f"{name} failed{' after a retry' if attempt > 1 else ''} ({last})"),
            int((time.monotonic() - started) * 1000), attempt)
