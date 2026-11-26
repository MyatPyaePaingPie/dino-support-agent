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

# Where the policy markdown lives. The Docker image copies data/ to
# /app/data and sets SEED_DIR explicitly; local dev falls back to the repo.
SEED_DIR = Path(os.environ.get("SEED_DIR", str(REPO_ROOT / "data" / "seed_policies")))

# Comma-separated browser origins allowed to call the API (CORS).
# Local dev default; production sets the Vercel URL(s).
CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get("CORS_ORIGINS", "http://localhost:3000").split(",")
    if o.strip()
]
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "gpt-4o-mini")
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "text-embedding-3-small")
EMBEDDING_DIM = int(os.environ.get("EMBEDDING_DIM", "1536"))

# RAG confidence policy. Below CONFIDENCE_THRESHOLD the answer is escalated
# or re-verified instead of being served as-is.
CONFIDENCE_THRESHOLD = float(os.environ.get("CONFIDENCE_THRESHOLD", "0.55"))
# Below this, the agent asks a clarifying question instead of guessing.
SECONDARY_VERIFICATION_THRESHOLD = float(
    os.environ.get("SECONDARY_VERIFICATION_THRESHOLD", "0.35")
)

API_PORT = int(os.environ.get("API_PORT", "8000"))

# Test hook: when "1", mock tools raise a simulated failure so the
# fallback path can be exercised end to end. Never enable in the demo.
SIMULATE_TOOL_FAILURE = os.environ.get("SIMULATE_TOOL_FAILURE", "0") == "1"
