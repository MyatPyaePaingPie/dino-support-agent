# Dino Deliveries Support Agent

A fullstack customer support AI agent for **Dino Deliveries**, a fictional
company that ships live dinosaurs, hatchlings, and incubating eggs. Streaming
chat and live voice share one agent core: RAG over support policies with a
confidence gate, a guarded multi-step tool loop, observability, and graceful
fallbacks.

> Dino Deliveries is fictional, built for a technical assessment. All
> policies, customers, and shipments are invented.

**Status:** work in progress. Architecture, chunking choices, and trade-offs
will be documented here as the build lands.

## Stack

- **Backend:** FastAPI (Python 3.12), Postgres + pgvector, OpenAI
- **Frontend:** Next.js 15 (App Router, TypeScript), SSE streaming
- **Hosting:** Railway (backend + database), Cloudflare (frontend, static export)

## Run locally

Prerequisites: Python 3.12+, Node 20+, and a Postgres database with the
`vector` extension (local or hosted).

```bash
cp .env.example .env     # set OPENAI_API_KEY and DATABASE_URL

# Backend
cd backend
python -m venv .venv
# macOS/Linux: source .venv/bin/activate   Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000   # GET /health -> {"status": "ok"}

# Frontend (second terminal)
cd frontend
npm install
npm run dev                                 # http://localhost:3000
```

## Load and evaluate the knowledge base

```bash
cd backend
python -m app.seed             # embed new or changed policies into pgvector (idempotent)
python -m app.eval_retrieval   # retrieval hit@k and confidence-gate outcomes
```
