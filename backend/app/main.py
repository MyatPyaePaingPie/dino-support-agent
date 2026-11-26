"""FastAPI entrypoint: health check + SSE chat endpoint.

POST /chat streams server-sent events while the agent works:

  {"type": "status", "step": str, "detail": str}   live step updates
  {"type": "token", "text": str}                    answer text, streamed
  {"type": "retrieval", "decision": str, "best_similarity": float,
   "thresholds": {...}, "hits": [{chunk_id, title, section, similarity,
   vector_rank, keyword_rank}]}                     what the search found
  {"type": "trace", "latency_ms": int, "tokens": int, "tokens_in": int,
   "tokens_out": int, "cost_usd": float, "model": str | None,
   "fell_back": bool, "fallback_reason": str, "outcome": str,
   "reason": str, "cited": [chunk_id]}             end-of-turn summary
  {"type": "error", "message": str}                 fallback / escalation notice

Today the pipeline answers policy questions (retrieve -> gate -> grounded
answer). The tool loop, session memory, and per-call traces replace this
single path in the next steps; the event names stay the same.
"""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import config, grounding, llm, rag

app = FastAPI(title="Dino Deliveries Support Agent API", version="0.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


async def _stream_text(text: str):
    """Send a finished answer in small pieces so the UI renders it progressively.

    The answer is generated in full and verified BEFORE any of it is shown,
    so an unsupported answer is never half-displayed and then retracted.
    """
    words = text.split(" ")
    for i in range(0, len(words), 3):
        yield _sse({"type": "token", "text": " ".join(words[i:i + 3]) + " "})
        await asyncio.sleep(0.02)


async def _pipeline(message: str):
    started = time.monotonic()
    tokens_in = tokens_out = 0
    cost = 0.0
    summary = {"model": None, "fell_back": False, "fallback_reason": "",
               "outcome": "error", "reason": "", "cited": []}
    yield _sse({"type": "status", "step": "received", "detail": "Message received."})
    try:
        async with await rag.connect() as conn:
            yield _sse({"type": "status", "step": "retrieving",
                        "detail": "Searching Dino Deliveries policies..."})
            retrieval = await grounding.retrieve(conn, message)
        cost += retrieval.embed_cost_usd
        top = retrieval.hits[0] if retrieval.hits else None
        yield _sse({"type": "status", "step": "retrieving",
                    "detail": (f"Best match: {top.title} / {top.section} "
                               f"(similarity {retrieval.best_similarity:.2f}, "
                               f"gate: {retrieval.decision})") if top else "No policies found."})
        yield _sse({"type": "retrieval", "decision": retrieval.decision,
                    "best_similarity": round(retrieval.best_similarity, 3),
                    "thresholds": {"answer": config.RAG_ANSWER_THRESHOLD,
                                   "escalate": config.RAG_ESCALATE_THRESHOLD},
                    "hits": [{"chunk_id": h.chunk_id, "title": h.title, "section": h.section,
                              "similarity": round(h.similarity, 3),
                              "vector_rank": h.vector_rank, "keyword_rank": h.keyword_rank}
                             for h in retrieval.hits]})

        if retrieval.decision != "escalate":
            yield _sse({"type": "status", "step": "generating",
                        "detail": "Drafting an answer from the policies and checking its sources..."})
        result = await grounding.generate(message, retrieval)
        if result.llm_call:
            tokens_in, tokens_out = result.llm_call.tokens_in, result.llm_call.tokens_out
            cost += result.llm_call.cost_usd
            summary["model"] = result.llm_call.model
            if result.llm_call.fell_back:
                why = ", ".join(result.llm_call.errors) or "unknown error"
                summary.update(fell_back=True, fallback_reason=why)
                yield _sse({"type": "status", "step": "generating",
                            "detail": f"Primary model failed ({why}); answered with {result.llm_call.model}."})

        summary.update(outcome=result.status, reason=result.reason,
                       cited=[h.chunk_id for h in result.citations])
        async for event in _stream_text(result.answer):
            yield event
        if result.status == "answered":
            sources = "; ".join(f"{h.title} / {h.section}" for h in result.citations)
            yield _sse({"type": "token", "text": f"\n\nSources: {sources}"})
        elif result.status == "escalated":
            yield _sse({"type": "status", "step": "escalated", "detail": f"Escalated: {result.reason}."})
    except llm.LLMUnavailable:
        summary["reason"] = "every model attempt failed"
        yield _sse({"type": "error", "message": (
            "Our answer service is not responding right now. Please try again in a "
            "moment, or ask to be connected to a human agent.")})
    except Exception as exc:  # never leave the stream hanging; surface, don't swallow
        yield _sse({"type": "error", "message": f"Something went wrong ({type(exc).__name__}). Please try again."})
        raise
    finally:
        yield _sse({"type": "trace", "latency_ms": int((time.monotonic() - started) * 1000),
                    "tokens": tokens_in + tokens_out, "tokens_in": tokens_in,
                    "tokens_out": tokens_out, "cost_usd": round(cost, 6), **summary})
        yield _sse({"type": "status", "step": "done", "detail": "Complete."})


@app.post("/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    """Stream the agent's answer as server-sent events."""
    return StreamingResponse(
        _pipeline(req.message),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
