"""The mock CRM: customers and shipments from data/*.json.

Seed files store times as "hours ago" so the demo never goes stale. They are
anchored to real timestamps once, when this module is imported (process
start). Every policy window (48 h damage, 14 day credit) is then measured
against the real clock, exactly as it would be against a real database.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from . import config

DATA_DIR = config.REPO_ROOT / "data"
LOADED_AT = datetime.now(timezone.utc)


def _at(hours_ago: float | None) -> datetime | None:
    return None if hours_ago is None else LOADED_AT - timedelta(hours=hours_ago)


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    email: str
    organization: str | None
    tier: str
    permits: tuple[str, ...]
    contract_type: str
    contract_status: str
    contract_ends_at: datetime | None
    invoice_overdue_days: int | None


@dataclass(frozen=True)
class Event:
    at: datetime
    text: str


@dataclass(frozen=True)
class Shipment:
    shipment_id: str
    customer_id: str
    species: str
    diet: str
    stage: str
    declared_value_usd: float
    shipping_fee_usd: float
    origin: str
    destination: str
    status: str
    dispatched_at: datetime
    delivered_at: datetime | None
    disruption: dict | None
    events: tuple[Event, ...]

    @property
    def transit_hours(self) -> float | None:
        if self.delivered_at is None:
            return None
        return (self.delivered_at - self.dispatched_at).total_seconds() / 3600

    def hours_since_delivery(self, now: datetime) -> float | None:
        if self.delivered_at is None:
            return None
        return (now - self.delivered_at).total_seconds() / 3600

    @property
    def out_for_delivery(self) -> bool:
        return any(e.text.lower().startswith("out for delivery") for e in self.events)

    @property
    def feeding_times(self) -> list[datetime]:
        """Juvenile feeding log: dispatch feed plus every 'Fed by' event."""
        return sorted(e.at for e in self.events if "fed " in e.text.lower())


def _load_customers() -> dict[str, Customer]:
    out = {}
    for c in json.loads((DATA_DIR / "customers.json").read_text(encoding="utf-8")):
        k = c["contract"]
        ends = k.get("ends_in_days")
        out[c["customer_id"]] = Customer(
            customer_id=c["customer_id"], name=c["name"], email=c["email"],
            organization=c["organization"], tier=c["tier"], permits=tuple(c["permits"]),
            contract_type=k["type"], contract_status=k["status"],
            contract_ends_at=None if ends is None else LOADED_AT + timedelta(days=ends),
            invoice_overdue_days=k.get("invoice_overdue_days"))
    return out


def _load_shipments() -> dict[str, Shipment]:
    out = {}
    for s in json.loads((DATA_DIR / "shipments.json").read_text(encoding="utf-8")):
        out[s["shipment_id"]] = Shipment(
            shipment_id=s["shipment_id"], customer_id=s["customer_id"], species=s["species"],
            diet=s["diet"], stage=s["stage"], declared_value_usd=s["declared_value_usd"],
            shipping_fee_usd=s["shipping_fee_usd"], origin=s["origin"],
            destination=s["destination"], status=s["status"],
            dispatched_at=_at(s["dispatched_hours_ago"]), delivered_at=_at(s["delivered_hours_ago"]),
            disruption=s["disruption"],
            events=tuple(Event(_at(e["hours_ago"]), e["event"]) for e in s["events"]))
    return out


CUSTOMERS = _load_customers()
SHIPMENTS = _load_shipments()


def customer(customer_id: str) -> Customer | None:
    return CUSTOMERS.get(customer_id.strip().upper())


def shipment(shipment_id: str) -> Shipment | None:
    return SHIPMENTS.get(shipment_id.strip().upper())


def shipments_for(customer_id: str) -> list[Shipment]:
    return [s for s in SHIPMENTS.values() if s.customer_id == customer_id]
