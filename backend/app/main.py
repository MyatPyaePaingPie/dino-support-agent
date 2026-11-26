"""FastAPI entrypoint: health check + SSE chat endpoint.

POST /chat runs one agent turn (app/agent.py) and streams server-sent events:

  {"type": "session", "session_id": str}            the server-issued session id
  {"type": "status", "step": str, "detail": str}    live step updates
  {"type": "tool_start", "id", "tool", "label", "args"}   a tool began (PII redacted)
  {"type": "tool_end", "id", "tool", "ok", "summary", "latency_ms", "attempts"}
  {"type": "retrieval", ...}                        chunks and scores from search_policies
  {"type": "token", "text": str}                    answer text, streamed
  {"type": "trace", ...}                            end-of-turn totals plus one span per
                                                    model call and tool call
  {"type": "error", "message": str}                 fallback notice
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import agent, config, rag, sessions


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with await rag.connect() as conn:  # create session tables once, at startup
        await sessions.ensure_schema(conn)
    yield


app = FastAPI(title="Dino Deliveries Support Agent API", version="0.3.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None
    channel: Literal["chat", "voice"] = "chat"


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


async def _sse(events):
    async for event in events:
        yield f"data: {json.dumps(event, default=str)}\n\n"


@app.get("/sessions/{session_id}")
async def get_session(session_id: str) -> dict:
    """The conversation so far, so a reloaded page shows what the agent remembers."""
    async with await rag.connect() as conn:
        t = await sessions.transcript(conn, session_id)
    if t is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return t


@app.post("/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    """Run one agent turn and stream its events."""
    return StreamingResponse(
        _sse(agent.run_turn(req.session_id, req.message, req.channel)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
