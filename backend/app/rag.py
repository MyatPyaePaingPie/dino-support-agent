"""RAG layer: pgvector storage, chunking, retrieval.

Skeleton only. chunk_text() is implemented; embedding and retrieval are
stubs with clear TODOs for Nov 27-29. Nothing in this module connects to
the database at import time, so the API can start without Postgres running.
"""

from __future__ import annotations

import re
from typing import Iterable

from . import config

# Chunking policy (see README.md for rationale):
# - split on blank lines first (policy docs are written in short sections),
# - then split long sections on sentence boundaries,
# - target ~400 tokens (~1600 chars), overlap 100 chars so a rule that
#   straddles a boundary is still retrievable whole.
CHUNK_TARGET_CHARS = 1600
CHUNK_OVERLAP_CHARS = 100


def chunk_text(text: str, source: str) -> list[dict]:
    """Split a policy document into overlapping chunks.

    Returns a list of {"source", "chunk_index", "content"} dicts.
    Deterministic: same document always produces the same chunks.
    """
    # Split into sections anchored on markdown headings, so each rule keeps
    # its heading with its body: a heading-only chunk is useless for
    # retrieval, and a body without its heading loses its meaning.
    parts = re.split(r"(?m)^(#{1,6}\s+.*)$", text)
    sections: list[str] = []
    current = ""

    def _is_heading_only(s: str) -> bool:
        lines = [ln for ln in s.split("\n") if ln.strip()]
        return bool(lines) and all(ln.lstrip().startswith("#") for ln in lines)

    for part in parts:
        part = part.strip()
        if not part:
            continue
        if re.match(r"^#{1,6}\s+", part):
            if not current:
                current = part
            elif _is_heading_only(current):
                # Title followed by a subheading: keep accumulating
                # headings until body text arrives.
                current = f"{current}\n{part}"
            else:
                sections.append(current.strip())
                current = part
        else:
            current = f"{current}\n{part}" if current else part
    if current.strip():
        sections.append(current.strip())
    chunks: list[dict] = []

    def _emit(content: str) -> None:
        chunks.append({"source": source, "chunk_index": len(chunks),
                       "content": content})

    for section in sections:
        if len(section) <= CHUNK_TARGET_CHARS:
            _emit(section)
            continue
        # Long section: split on sentence boundaries, pack sentences into
        # chunks up to the target size with overlap carried from the tail.
        sentences = re.split(r"(?<=[.!?])\s+", section)
        buf = ""
        for sentence in sentences:
            if len(buf) + len(sentence) + 1 > CHUNK_TARGET_CHARS and buf:
                _emit(buf)
                buf = buf[-CHUNK_OVERLAP_CHARS:]
            buf = f"{buf} {sentence}".strip()
        if buf:
            _emit(buf)
    return chunks


def get_connection():
    """Open a psycopg connection to the pgvector database.

    TODO (Nov 27): call this from a startup hook / seed script, not per
    request. Keep a single connection pool for the app lifetime.
    """
    import psycopg

    return psycopg.connect(config.DATABASE_URL)


def ensure_schema(conn) -> None:
    """Create the extension and the embeddings table if missing.

    The same DDL lives in docker/init.sql for fresh containers; this is
    the idempotent version for existing databases.
    """
    with conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cur.execute(
            f"""CREATE TABLE IF NOT EXISTS policy_chunks (
                id SERIAL PRIMARY KEY,
                source TEXT NOT NULL,
                chunk_index INT NOT NULL,
                content TEXT NOT NULL,
                embedding vector({config.EMBEDDING_DIM})
            )"""
        )
        # No vector index on purpose: at a few dozen chunks an exact scan is
        # instant and always returns the true nearest neighbours. An ivfflat
        # index built on an empty table (and probed one list at a time) can
        # silently miss the best chunk. Revisit (HNSW) past ~10k chunks.
    conn.commit()


def embed_texts(texts: list[str]) -> list[list[float]]:
    """TODO (Nov 27): embed texts with config.EMBEDDING_MODEL.

    Use the OpenAI client with the key from config.OPENAI_API_KEY. Return
    one vector per input text, in order. Raise a clear error when the key
    is missing so local dev fails loudly instead of silently returning
    empty retrieval.
    """
    raise NotImplementedError(
        "embed_texts() is a stub. Wire up the OpenAI embeddings call "
        "(config.EMBEDDING_MODEL) on Nov 27."
    )


def index_document(conn, source: str, text: str) -> int:
    """TODO (Nov 27): chunk, embed, and upsert one policy document.

    Delete existing rows for `source` first so re-indexing is idempotent.
    Returns the number of chunks stored.
    """
    raise NotImplementedError(
        "index_document() is a stub. Implement chunk -> embed -> insert "
        "on Nov 27, then run it over data/seed_policies/."
    )


def search(conn, query: str, top_k: int = 5) -> list[dict]:
    """TODO (Nov 27-28): retrieve the most relevant chunks for a query.

    Embed the query, run cosine-similarity search over policy_chunks,
    return [{"source", "content", "score"}] sorted by score desc.
    The caller applies config.CONFIDENCE_THRESHOLD to decide whether the
    top hit is trustworthy enough to answer from, or to escalate.
    """
    raise NotImplementedError(
        "search() is a stub. Implement query embedding + cosine search "
        "on Nov 27-28."
    )


def iter_seed_documents() -> Iterable[tuple[str, str]]:
    """Yield (source_filename, text) for every policy in config.SEED_DIR.

    Fails loudly when no documents are found: a missing or mis-mounted seed
    directory must not produce an empty index that escalates every question.
    """
    paths = sorted(config.SEED_DIR.glob("*.md"))
    if not paths:
        raise FileNotFoundError(
            f"No policy documents found in {config.SEED_DIR}. "
            "Set SEED_DIR or check that data/seed_policies was copied."
        )
    for path in paths:
        yield path.name, path.read_text(encoding="utf-8")
