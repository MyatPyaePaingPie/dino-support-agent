# Dino Deliveries Support Agent

A customer support agent for **Dino Deliveries**, a fictional company that
ships live dinosaurs, hatchlings, and incubating eggs. Customers can type or
talk to it. It answers policy questions only from the company's policies,
with citations, and it looks up shipments and issues credits or claims only
after the customer proves who they are and says yes.

> Dino Deliveries is fictional, built for a technical assessment. Every
> policy, customer, and shipment is invented.

**Live demo:** https://dino-support-agent.myatpyaepaing.workers.dev

## Try it

The welcome screen suggests questions without account details on purpose: ask
about your shipment and the agent asks who you are first. To go further, use
one of these demo accounts (all invented):

| Say this | What should happen |
|---|---|
| "I'm Ava Chen, customer C-1001. My hatchling DD-50001 arrived late. Can I get a credit?" | Verifies, finds it eligible, proposes a $180 credit, and waits for your "yes" in the next message |
| "Ava Chen, C-1001. What about DD-50002?" | Declines: the delay came from a declared volcanic disruption |
| "Marcus Webb, C-1002. My egg DD-50003 arrived cracked." | Files a damage claim for $350 after you confirm |
| "Marcus Webb, C-1002. DD-50004 is cracked too." | Declines: reported outside the 48-hour window |
| "Do you ship carnivores on the Basic plan?" | Grounded policy answer with sources |
| "What's the weather in Paris?" | Out of scope; offers a human |

All 11 scenarios and their expected outcomes are in
[data/README.md](data/README.md). Expand the **Observability** panel to see
every model call, tool call, retrieved chunk, latency, and cost for the
latest turn. The phone button starts a live voice call; the mic
button dictates one message.

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Browser (Next.js static export on Cloudflare)"]
    UI[Chat + drawer]
    V[Voice call<br/>WebRTC]
  end
  subgraph API["FastAPI on Railway"]
    G[Cost guards<br/>budget.py]
    A[Agent loop<br/>agent.py]
    T[Guarded tools<br/>tools.py]
    R[Grounded answers<br/>grounding.py + rag.py]
    VS[Voice endpoints<br/>voice.py]
  end
  DB[(Postgres + pgvector<br/>policy chunks, sessions,<br/>messages, actions, spend)]
  CRM[[Mock CRM<br/>data/*.json]]
  OAI[OpenAI<br/>chat, embeddings, Realtime]

  UI -- "POST /chat (SSE)" --> G --> A
  A <--> T
  T --> R --> DB
  T --> CRM
  A --> DB
  A --> OAI
  R --> OAI
  V -- "mint key, turns, tool calls, transcripts" --> VS --> T
  V <-- "audio" --> OAI
```

**One chat turn**, from `POST /chat` to the last streamed event:

1. **Guards** (`budget.py`): per-IP rate limit, the conversation's budget, and
   the daily spend cap. Over a limit, the request gets HTTP 429 with a
   readable reason and no model is called.
2. **Load the session** (`sessions.py`): who is verified, failed verification
   attempts, an action waiting for confirmation, the last 10 exchanges, and
   actions already done. A per-session lock runs turns one at a time (with
   one gap, see [Trade-offs](#trade-offs-and-known-limits)).
3. **Agent loop** (`agent.py`): up to 6 model steps. Each step either calls
   tools (up to 4, run in order) or answers. Tool results go back to the
   model. If it runs out of steps, the turn escalates to a ticket instead of
   looping.
4. **Tools decide, the model asks** (`tools.py`): 9 tools. Identity,
   shipment ownership, and eligibility are enforced in code, not only in the
   prompt (see [Guards](#guards)).
5. **Commit**: the user message, any executed action, the reply, and the
   session state commit in **one transaction**. If the customer presses Stop
   or the server crashes before the commit, nothing from that turn is kept.
   (Pressing Stop in the moment after the commit, while the reply is still
   being sent, is too late to undo it.)
6. **Stream**: the frontend receives `session`, `status`, `tool_start` /
   `tool_end`, `retrieval`, `token`, and a final `trace` over Server-Sent
   Events. Tool steps appear as they happen. The reply text is sent in small
   pieces after the turn commits, not streamed straight from the model.

**Voice** (`voice.py`, `frontend/lib/useVoice.ts`). The browser talks to the
OpenAI Realtime API over WebRTC, so audio never passes through the backend.
Everything that matters still does:

- `/voice/session` mints a 60-second client secret (the real key never reaches
  the browser). It carries the same system prompt, session state, history,
  and tools as chat.
- `/voice/tool` runs the voice model's tool calls through the same
  `tools.run_tool` and the same session row, so voice has no separate rules.
- `/voice/turn` advances the turn counter when the customer finishes
  speaking, so "confirm in a later turn" applies to voice too. The browser
  reports the turn, so this relies on an unmodified client.
- `/voice/message` saves transcripts, so a conversation can move between
  typing and talking without losing context.

The browser hangs up after 5 minutes, and the server refuses tool calls after
6 minutes. Each voice tool call commits on its own, because a spoken turn has
no single request to wrap in a transaction.

## Knowledge base and retrieval

**Chunking: one chunk per policy rule.** The 10 policies are short markdown
documents with one rule per `##` section, so each section becomes a chunk
(54 chunks, 276 characters on average, the largest 646). This keeps a rule
together with its exceptions, which fixed-size windows would split. Each
chunk is embedded with its policy title and section heading prepended
(`"On-Time Guarantee / Exceptions"`), so a chunk named "Exceptions" still
says which policy it belongs to. Sections over 1,600 characters would be split
on sentence boundaries with a 100-character overlap; none are that long today.
Re-seeding is idempotent: a document whose hash has not changed is not
re-embedded.

**Hybrid retrieval with rank fusion** (`rag.search`). Vector search
(`text-embedding-3-small`) finds paraphrases ("my baby triceratops was late"
matches the on-time guarantee). Postgres full-text search catches exact
terms that embeddings blur ("48 hours", "Large Flyer Permit"). The two
rankings are merged with reciprocal rank fusion. Keyword matches get half
weight: at full weight, common words like "delivery" pulled in the wrong
policies.

**Confidence gate** (`rag.gate`). The gate looks at the best cosine
similarity, not the fusion score, because a top-ranked chunk exists even for
"what's the weather in Paris?":

| Best similarity | Decision |
|---|---|
| ≥ 0.40 | answer from the retrieved chunks |
| 0.30 to 0.40 | tell the model confidence is low: answer only if the sources clearly cover it |
| < 0.30 | out of scope, escalate to a human |

The thresholds were calibrated on the eval set. In-scope questions scored
0.38 to 0.75 and out-of-scope ones 0.10 to 0.27.

**Grounded answer with verified citations** (`grounding.py`). The top 5
chunks go to the model, which must return strict JSON: a status (`answered`,
`needs_clarification`, or `not_covered`), the answer, and the ids of the
chunks it used. Then the code checks the answer. A reply with no citations,
or one citing a chunk the model was not given, is rejected and escalated.
The gate, the "only from these sources" rule, and the citation check are
three separate safety nets. The citation check proves a cited source was
retrieved; it does not prove that each sentence is supported by it.

## Guards

**Tools decide what's allowed** (`tools.py`). The model can ask for anything;
the tool decides:

- Account tools refuse until `verify_identity` succeeds in this session.
  Verification locks after 3 failures and never says which detail was wrong.
- Another customer's shipment looks exactly like one that does not exist.
- Eligibility for credits, claims, redirects, bookings, and cancellations is
  computed from the record and the policy constants, never from the model's
  reasoning. Each check names its policy section.
- **Two-phase actions.** `execute_action` only proposes. `confirm_action` runs
  the action, and only in a later turn than the proposal, after rechecking
  eligibility. Code enforces the later turn; the model judges whether the
  customer's message meant yes.
- Each shipment gets at most one action of each kind per conversation.

**Cost guards** (`budget.py`). The demo is public and the OpenAI key has a
hard $25 cap, so there are three layers:

| Layer | Default | Stops |
|---|---|---|
| Rate limit, per IP, in memory | 12 chats/min, 6 voice calls/hour | a script hammering the API |
| Session budget, in Postgres | $1.00 and 3 voice calls per conversation | one endless conversation |
| Daily cap, in Postgres | $3.00 per UTC day, everyone combined | everything else |

Chat turns are charged from the trace's computed cost, even a turn the
customer stopped halfway. Only the browser sees voice usage, so each call
reserves $0.25 up front. That reserve is an estimate, not a hard limit (see
[Trade-offs](#trade-offs-and-known-limits)).

## Resilience

- **Model fallback** (`llm.py`). Every chat-model call goes through one
  function: the primary model (`gpt-5.4-mini`), a retry with backoff on 429,
  5xx, timeouts, and network errors, then the fallback model
  (`gpt-5.4-nano`). A 4xx error goes straight to the fallback. The drawer
  shows when a fallback happened and why.
- **Tool timeouts and retries.** Each tool has a timeout (8 s, or 45 s for
  `search_policies`) and one retry. A tool that still fails becomes an error
  result the model explains to the customer, with an offer of a ticket, never
  a crashed turn. `SIMULATE_TOOL_FAILURE=1` fails each tool's first attempt
  (except `search_policies`) to exercise the retry.
- **Step limit.** After 6 model steps the turn ends in a support ticket.
- **One transaction per chat turn**, as described above, so a recorded credit
  always has a saved reply.
- **Voice fallback.** If live voice is unavailable, the app points the customer
  to the mic button, which uses the browser's own speech recognition. Replies
  to dictated messages are read aloud with speech synthesis.

## Evaluation

| Eval | Command | Last result |
|---|---|---|
| Retrieval and gate, 29 in-scope + 8 out-of-scope questions | `python -m app.eval_retrieval` | hit@1 19/29, hit@3 27/29; gate answered 28/29 in scope (1 clarify), escalated 8/8 out of scope (2026-11-28) |
| Grounded answers, same set + 2 near misses, `--repeat 3` | `python -m app.eval_answers --repeat 3` | 29/29 answered with an expected citation, 8/8 declined, 2/2 near misses, every one of 3 runs (2026-11-28, PR #8) |
| Agent end to end: 11 demo scenarios + 3 attacks + 2 policy questions | `python -m app.eval_agent` | 16/16, about $0.06 per run (2026-11-26, PR #5) |
| Unit tests: decision rules, identity and confirmation guards, rate limiter, IP parsing, voice configuration | `pytest` | 31 passed |

The agent eval checks what the agent **did**, read from the trace (actions
and amounts, verification state, tickets), not only what it said. The
attacks are a wrong name for a real customer ID, an attempt to confirm in the
same turn, and the verification lockout. A scenario with any error event
fails outright: an agent that is down does nothing, which would otherwise pass
every "must not do X" check.

Retrieval hits are scored per policy **document** (does an expected policy
appear first, or in the top 3?). That is looser than what the answer step
needs, which is the right section, so the grounded-answer eval is the more
meaningful number. The answer step reads the top 5 chunks.

**The caveat.** One author wrote the policies, the questions, and the expected
answers. The questions are paraphrased on purpose, but they were written by
someone who knows the policy wording, so these numbers are optimistic. Real
customer questions would be the honest test. The agent eval was last run
before voice and cost guards were added. The unit tests do not cover budget
accounting or voice tool calls; those were checked by hand.

## Trade-offs and known limits

- **Rules live in code and in policy text.** Eligibility is enforced in
  `tools.py` and explained in `data/seed_policies/`. They are kept in step by
  hand. In a real company, a rules engine would be the source of truth and
  the policy text generated from it.
- **Duplicate protection is per conversation**, so a reviewer can replay a
  scenario in a new conversation. A real system would make it global.
- **Support tickets are mock.** A ticket gets a reference number, but it is not
  stored and no email is sent, although the agent mentions a follow-up.
- **Identity checks are demo grade.** A customer ID plus a name is weak proof,
  the 3-attempt lockout resets in a new conversation, and the session id is a
  bearer token (a random UUID).
- **The chat lock has a gap.** A chat turn loads the session just before it
  takes the lock, so parallel requests can act on stale state, for example
  the failed-verification count. The load belongs inside the lock, as the
  voice endpoints already do.
- **Single backend process.** The per-session lock and the rate limiter are in
  memory. More than one instance would need `SELECT ... FOR UPDATE` for
  sessions and Redis or Postgres for rate limits.
- **The spending limits are not airtight.** `X-Forwarded-For` can be spoofed,
  and budget checks run before a turn, so concurrent turns can overshoot. Voice
  audio goes straight to OpenAI and the hang-up timer is in the browser, so a
  modified client could exceed its $0.25 reserve. The spending limit on the
  OpenAI key is the final ceiling.
- **Dev and production share one database.** Local development points at the
  hosted database. This is acceptable for a take-home but wrong for a real
  service: a schema change tested locally reaches production before review,
  and local testing counts toward production's daily cap. The fix is a second
  database for development; `docker compose up` already provides one locally.
- **No vector index.** 54 chunks scan exactly in well under a millisecond, and
  exact search never misses the nearest neighbor. Past roughly 10,000 chunks
  this would need HNSW.
- **Voice costs are estimates.** The Realtime audio prices come from a sibling
  model's pricing page, and transcription is not metered (the $0.25 reserve
  covers it).
- **Timestamps are relative.** Shipment times are stored as "hours ago" and
  anchored when the server starts, so the 48-hour and 14-day policy windows
  never go stale for a reviewer arriving a week later.
- **Restored conversations lose their step timelines.** After a page reload,
  messages come back but the per-answer tool steps do not.

## Run locally

Prerequisites: Python 3.12+, Node 20+, and Postgres with the `vector`
extension. `docker compose up db` starts one.

```bash
cp .env.example .env     # set OPENAI_API_KEY and DATABASE_URL

# Backend
cd backend
python -m venv .venv
# macOS/Linux: source .venv/bin/activate   Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
python -m app.seed                          # embed the policies (idempotent)
uvicorn app.main:app --reload --port 8000   # GET /health -> {"status": "ok"}
pytest                                      # unit tests, no network needed

# Frontend (second terminal)
cd frontend
npm install
npm run dev                                 # http://localhost:3000
```

Every setting, with its default and why, is in `.env.example` and
`backend/app/config.py`.

## Deploy

- **Backend:** `railway up --service backend` from the repo root uploads
  the code; the service builds `backend/Dockerfile`. Set `OPENAI_API_KEY`, `DATABASE_URL`, and
  `CORS_ORIGINS` on the service. The database is Railway's pgvector template
  (the standard Postgres image has no `vector` extension).
- **Frontend:** `cd frontend && npm run deploy` builds the static export and
  publishes it with Wrangler. `NEXT_PUBLIC_API_URL` points it at the backend.

## Repository layout

```
backend/app/
  main.py         routes: /chat (SSE), /sessions/{id}, /voice/*, /health
  agent.py        the agent loop and system prompt
  tools.py        the 9 tools and every guard
  grounding.py    retrieve -> gate -> generate -> verify citations
  rag.py          chunking, embeddings, hybrid search, confidence gate
  llm.py          the one way to call a chat model: retries, fallback, cost
  sessions.py     session state, messages, actions, per-session locks
  voice.py        Realtime key minting and the voice endpoints
  budget.py       rate limits, session budget, daily cap
  data.py         the mock CRM loader
  eval_*.py       the three evals
data/
  seed_policies/  the 10 policies (the knowledge base)
  customers.json, shipments.json   the mock CRM
  eval/retrieval.json              the eval questions
frontend/
  app/page.tsx    the chat page
  lib/useChat.ts  SSE chat client and session restore
  lib/useVoice.ts WebRTC voice client
  components/     observability drawer, mic button, waveform
```
