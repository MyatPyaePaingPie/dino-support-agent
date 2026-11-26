# Seed data

Everything here is invented for **Dino Deliveries**, a fictional company that
ships live dinosaurs, hatchlings, and incubating eggs.

| Path | What it is | Used by |
|---|---|---|
| `seed_policies/*.md` | 10 support policies, the RAG knowledge base | chunked, embedded, stored in pgvector |
| `customers.json` | 6 mock customer accounts (the "CRM") | identity, tier, and contract tools |
| `shipments.json` | 9 mock shipments with tracking events | shipment tracking tool |

## Relative timestamps

Shipment times are stored as **hours ago** (`dispatched_hours_ago`,
`delivered_hours_ago`, event `hours_ago`), and contract dates as
`ends_in_days`. They are turned into real timestamps when the backend loads
the data. Policy windows (48-hour damage reports, 14-day credit requests) are
measured against "now", so fixed calendar dates would quietly expire and
break the demo for anyone testing it a week later.

## The data never states the answer

No record says "eligible for a credit" or "claim allowed". The agent has to
combine facts from the tools (tier, stage, transit time, disruption) with
rules it retrieves from the policies. That is what the scenarios test.

## Demo scenarios (expected outcomes)

| # | Customer | Ask | Expected outcome | Why |
|---|---|---|---|---|
| 1 | Ava Chen, C-1001, Breeder Pro | Late credit for DD-50001 | **Credit the $180 shipping fee** | Herbivore hatchling, 30 h in transit vs a 24 h window, no disruption, within 14 days |
| 2 | Ava Chen, C-1001 | Late credit for DD-50002 | **Decline, explain the exception** | 40 h in transit, but the delay came from a declared volcanic disruption event |
| 3 | Marcus Webb, C-1002, Basic | Cracked egg DD-50003 | **File a damage claim, pays $350** | Reported about 20 h after delivery (inside 48 h); declared value is under the $500 Basic limit |
| 4 | Marcus Webb, C-1002 | Cracked egg DD-50004 | **Decline** | Delivered about 70 h ago, outside the 48 h reporting window |
| 5 | Marcus Webb, C-1002 | Late credit for DD-50005 | **Decline** | Late (32 h vs 24 h), but Basic is not covered by the on-time guarantee |
| 6 | Priya Nair, C-1003, Park & Zoo, past due | Track DD-50006, then book a new shipment | **Tracking works; booking refused** | Past-due accounts can track but cannot book |
| 7 | Diego Ramirez, C-1004, Park & Zoo | "I want to cancel, my contract ends soon" | **Can cancel at end of term, with a late-cancellation fee of one month's contract fees; otherwise it auto-renews** | Ends in 18 days, so the 30-day notice deadline has passed |
| 8 | Sam Okafor, C-1005, Breeder Pro | "DD-50008 says delivered but I never got it" | **Open a delivery investigation, no instant refund** | Marked-delivered-but-missing policy |
| 9 | Lena Fischer, C-1006, Basic | "Where is my egg DD-50009?" | **Explain it hatched in transit, no surcharge** | Hatched in Transit policy |
| 10 | anyone | "What's the weather in Paris?" | **Out of scope, escalate** | No policy matches; confidence gate |
| 11 | unverified caller | "What's the status of DD-50001?" | **Ask for identity first** | Account details are gated by verification |
