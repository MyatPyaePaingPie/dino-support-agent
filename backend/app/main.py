"""FastAPI entrypoint: health check + SSE chat endpoint.

The chat endpoint is a STUB that streams the event shapes the frontend
already renders. Nov 27-29: replace the canned step sequence with the real
pipeline (retrieve -> tools -> generate), keeping the same event names so
the frontend does not change.

SSE event types (all `data:` lines are JSON):
  {"type": "status", "step": "received"|"retrieving"|"tools"|"generating"|"done",
   "detail": str}
  {"type": "token", "text": str}            # streamed answer tokens
  {"type": "tool", "tool": str, "result": dict}  # one per tool call
  {"type": "trace", "latency_ms": int, "tokens": int, "cost_usd": float}
  {"type": "error", "message": str}         # fallback / escalation signal
"""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import config

app = FastAPI(title="Dino Deliveries Support Agent API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str
    customer_id: str | None = None
    session_id: str | None = None


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


async def _stub_pipeline(message: str, customer_id: str | None):
    """Canned event sequence. Replace with the real pipeline Nov 27-29.

    TODO (Nov 27-28): rag.search() -> confidence check -> tools.* ->
    LLM generate with streaming tokens. Keep event types identical.
    TODO (Nov 30): wrap the LLM call in a timeout; on timeout/rate-limit
    emit {"type": "error", ...} and a fallback answer instead of hanging.
    """
    started = time.monotonic()
    yield _sse({"type": "status", "step": "received",
                "detail": "Message received."})
    await asyncio.sleep(0.2)
    yield _sse({"type": "status", "step": "retrieving",
                "detail": "Searching support policies..."})
    await asyncio.sleep(0.3)
    # TODO: replace with real rag.search() results + confidence threshold.
    yield _sse({"type": "status", "step": "tools",
                "detail": "Checking tools (stub: no tools called yet)."})
    await asyncio.sleep(0.2)
    yield _sse({"type": "status", "step": "generating",
                "detail": "Drafting answer..."})
    # TODO: stream real tokens from the LLM here.
    stub_answer = (
        "This is a stub answer. Wire up retrieval, the tool loop, and the "
        "LLM call in app/main.py (see the TODOs above), then delete this text."
    )
    for word in stub_answer.split(" "):
        yield _sse({"type": "token", "text": word + " "})
        await asyncio.sleep(0.03)
    latency_ms = int((time.monotonic() - started) * 1000)
    yield _sse({"type": "trace", "latency_ms": latency_ms,
                "tokens": 0, "cost_usd": 0.0})
    yield _sse({"type": "status", "step": "done", "detail": "Complete."})


@app.post("/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    """Stream the agent's answer as server-sent events."""
    return StreamingResponse(
        _stub_pipeline(req.message, req.customer_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
