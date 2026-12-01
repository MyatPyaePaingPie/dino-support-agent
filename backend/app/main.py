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

Voice (app/voice.py): POST /voice/session, /voice/turn, /voice/tool, /voice/message.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, BeforeValidator, Field

from . import agent, budget, config, rag, sessions, voice


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with await rag.connect() as conn:  # create session tables once, at startup
        await sessions.ensure_schema(conn)
        await budget.ensure_schema(conn)
    yield


app = FastAPI(title="Dino Deliveries Support Agent API", version="0.3.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _storable(v):
    """Drop what Postgres text cannot hold: NUL bytes and unpaired surrogates."""
    return v.encode("utf-8", "ignore").decode().replace("\x00", "") if isinstance(v, str) else v


Text = Annotated[str, BeforeValidator(_storable)]


class ChatRequest(BaseModel):
    message: Text = Field(min_length=1, max_length=2000)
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


async def _guard(request: Request, kind: str, limit: int, window_s: float,
                 session_id: str | None, voice: bool = False) -> None:
    """Refuse with 429 (and a message the UI shows) before any money is spent."""
    if budget.rate_limited(budget.client_ip(request.headers, request.client and request.client.host),
                           kind, limit, window_s):
        raise HTTPException(status_code=429, detail="You're sending messages very quickly. Please wait a "
                                                    "moment and try again.")
    if msg := await budget.check(session_id, voice=voice):
        raise HTTPException(status_code=429, detail=msg)


@app.post("/chat")
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    """Run one agent turn and stream its events."""
    await _guard(request, "chat", config.RATE_LIMIT_CHAT_PER_MIN, 60, req.session_id)
    return StreamingResponse(
        _sse(agent.run_turn(req.session_id, req.message, req.channel)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class VoiceSessionRequest(BaseModel):
    session_id: str | None = None


class VoiceTurnRequest(BaseModel):
    session_id: str


class VoiceToolRequest(BaseModel):
    session_id: str
    name: str = Field(max_length=64)
    arguments: str = Field(default="{}", max_length=4000)


class VoiceMessageRequest(BaseModel):
    session_id: str
    role: Literal["user", "assistant"]
    text: Text = Field(min_length=1, max_length=4000)


@app.post("/voice/session")
async def voice_session(req: VoiceSessionRequest, request: Request) -> dict:
    """Mint a short-lived OpenAI Realtime secret for one voice call."""
    if not config.OPENAI_API_KEY:
        raise HTTPException(status_code=503, detail="Voice is not configured")
    await _guard(request, "voice", config.RATE_LIMIT_VOICE_PER_HOUR, 3600, req.session_id, voice=True)
    try:
        return await voice.mint(req.session_id)
    except Exception as exc:  # surface it; the browser falls back to speech recognition
        raise HTTPException(status_code=502, detail=f"Could not start a voice call ({type(exc).__name__})") from exc


def _or_404(result):
    if result is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return result


@app.post("/voice/turn")
async def voice_turn(req: VoiceTurnRequest) -> dict:
    """The customer finished speaking: a new turn starts."""
    return _or_404(await voice.next_turn(req.session_id))


@app.post("/voice/tool")
async def voice_tool(req: VoiceToolRequest) -> dict:
    """Run a tool call from the voice model through the same guarded tool runner as chat."""
    return _or_404(await voice.run_tool(req.session_id, req.name, req.arguments))


@app.post("/voice/message")
async def voice_message(req: VoiceMessageRequest) -> dict:
    """Save a finished voice transcript, so chat and later calls remember it."""
    return {"saved": _or_404(await voice.save_message(req.session_id, req.role, req.text) or None)}
