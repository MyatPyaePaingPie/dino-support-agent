"""Configuration from environment variables.

Loads .env from the repo root when present (local dev only). In production
the platform injects real env vars; never commit a real .env.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(REPO_ROOT / ".env")

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://dino:dino@localhost:5432/dino",
)

# Where data/ lives (policies, mock CRM, eval sets). Inside the image
# REPO_ROOT resolves to "/", not the repo, so the Dockerfile sets DATA_DIR;
# local dev falls back to the repo's data/. Every data path derives from it.
DATA_DIR = Path(os.environ.get("DATA_DIR", str(REPO_ROOT / "data")))
SEED_DIR = Path(os.environ.get("SEED_DIR", str(DATA_DIR / "seed_policies")))

# Comma-separated browser origins allowed to call the API (CORS).
# Local dev default; production sets the Cloudflare URL.
CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get("CORS_ORIGINS", "http://localhost:3000").split(",")
    if o.strip()
]
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")

# Chat models. Chosen 2026-11-26 from the models this key can list, after a
# live test of strict JSON output and latency: gpt-5.4-mini at low reasoning
# effort ("minimal" is rejected by this model family). The fallback is used
# when the primary times out, is rate limited, or errors.
LLM_MODEL = os.environ.get("LLM_MODEL", "gpt-5.4-mini")
LLM_FALLBACK_MODEL = os.environ.get("LLM_FALLBACK_MODEL", "gpt-5.4-nano")
LLM_REASONING_EFFORT = os.environ.get("LLM_REASONING_EFFORT", "low")
# The agent loop uses function tools, which Chat Completions only accepts
# with reasoning_effort "none" on gpt-5.4 models (HTTP 400 otherwise). The
# grounded-answer call has no tools and keeps LLM_REASONING_EFFORT.
LLM_AGENT_REASONING_EFFORT = os.environ.get("LLM_AGENT_REASONING_EFFORT", "none")
LLM_TIMEOUT_S = float(os.environ.get("LLM_TIMEOUT_S", "20"))

EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "text-embedding-3-small")
EMBEDDING_DIM = int(os.environ.get("EMBEDDING_DIM", "1536"))

# USD per 1M tokens (input, output), for the cost shown in the observability
# drawer. gpt-5.4 mini/nano: consistent across several third-party price
# listings in Nov 2026 (the official page did not render for us); embedding
# price from OpenAI's long-standing list. Recheck before quoting costs.
# Reasoning tokens are billed as output tokens.
PRICES_PER_1M = {
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "text-embedding-3-small": (0.02, 0.0),
}

# RAG confidence gate, on the best cosine similarity between the question and
# a policy chunk (see rag.gate). Calibrated on data/eval/retrieval.json with
# `python -m app.eval_retrieval`; rerun it after changing policies or models.
#   >= RAG_ANSWER_THRESHOLD   answer from the policies
#   >= RAG_ESCALATE_THRESHOLD ask a clarifying question
#   below                     out of scope, escalate to a human
# Measured (text-embedding-3-small, 52 chunks, 2026-11-26): in-scope best
# similarity 0.405-0.749; out-of-scope 0.100-0.271, plus "do you ship cats
# and dogs?" at 0.388, which lands in clarify (domain-adjacent, no policy).
# The 0.40 answer line sits in a narrow 0.388-0.405 gap: the grounding check
# after generation is the second safety net, not this threshold alone.
RAG_ANSWER_THRESHOLD = float(os.environ.get("RAG_ANSWER_THRESHOLD", "0.40"))
RAG_ESCALATE_THRESHOLD = float(os.environ.get("RAG_ESCALATE_THRESHOLD", "0.30"))

# Real-time voice (app/voice.py). gpt-realtime-mini: the cheaper Realtime
# model, chosen 2026-11-28 to fit the $25 key cap; short support calls do
# not need the full model. Each call is capped at VOICE_MAX_SECONDS.
REALTIME_MODEL = os.environ.get("REALTIME_MODEL", "gpt-realtime-mini")
REALTIME_VOICE = os.environ.get("REALTIME_VOICE", "marin")
REALTIME_TRANSCRIBE_MODEL = os.environ.get("REALTIME_TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")
VOICE_MAX_SECONDS = int(os.environ.get("VOICE_MAX_SECONDS", "300"))
# USD per 1M tokens for REALTIME_MODEL. Text rates are from OpenAI's
# gpt-realtime-mini model page (2026-11-28). Audio rates are the ones OpenAI
# lists for gpt-realtime-2.1-mini; the mini page did not show audio rates,
# so treat them as an estimate. Transcription is billed separately and is
# not included in the drawer's voice cost.
REALTIME_PRICES_PER_1M = {"text_in": 0.60, "text_out": 2.40, "audio_in": 10.00, "audio_out": 20.00}

# Cost guards (app/budget.py). The key has a hard $25 cap and the demo is
# public. A chat turn costs about $0.003-0.01; a 5-minute voice call about
# $0.20, so each call reserves VOICE_CALL_RESERVE_USD up front.
DAILY_BUDGET_USD = float(os.environ.get("DAILY_BUDGET_USD", "3.00"))
SESSION_BUDGET_USD = float(os.environ.get("SESSION_BUDGET_USD", "1.00"))
VOICE_CALL_RESERVE_USD = float(os.environ.get("VOICE_CALL_RESERVE_USD", "0.25"))
VOICE_CALLS_PER_SESSION = int(os.environ.get("VOICE_CALLS_PER_SESSION", "3"))
RATE_LIMIT_CHAT_PER_MIN = int(os.environ.get("RATE_LIMIT_CHAT_PER_MIN", "12"))
RATE_LIMIT_VOICE_PER_HOUR = int(os.environ.get("RATE_LIMIT_VOICE_PER_HOUR", "6"))

API_PORT = int(os.environ.get("API_PORT", "8000"))

# Test hook: when "1", mock tools raise a simulated failure so the
# fallback path can be exercised end to end. Never enable in the demo.
SIMULATE_TOOL_FAILURE = os.environ.get("SIMULATE_TOOL_FAILURE", "0") == "1"
