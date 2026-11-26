"""RAG layer: chunking, embedding, indexing, hybrid retrieval, confidence gate.

Pipeline:
  ingest:   policy markdown -> heading-anchored chunks -> embeddings -> pgvector
  retrieve: question -> (vector search + keyword search) -> reciprocal rank fusion
  gate:     best cosine similarity -> answer | clarify | escalate

Nothing here connects at import time, so the API can start without Postgres.
All database and OpenAI calls are async so they never block the event loop
that is streaming other users' SSE responses.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable, Literal

import psycopg
from openai import AsyncOpenAI

from . import config

# --------------------------------------------------------------------------
# Chunking
# --------------------------------------------------------------------------
# Policies are short markdown docs with one rule per "##" section, so each
# section becomes one chunk: a rule stays together with its exceptions.
# Sections longer than CHUNK_TARGET_CHARS (none in the current corpus) are
# split on sentence boundaries with a small overlap.
CHUNK_TARGET_CHARS = 1600
CHUNK_OVERLAP_CHARS = 100

_HEADING = re.compile(r"^#{1,6}\s+")


def _heading_text(line: str) -> str:
    return _HEADING.sub("", line.strip()).strip()


def chunk_text(text: str, source: str) -> list[dict]:
    """Split a policy document into chunks.

    Returns [{"source", "chunk_index", "title", "section", "content"}].
    `title` is the document's H1, `section` is the chunk's own heading; both
    are prepended when embedding so a chunk like "## Exceptions" still says
    which policy it belongs to. Deterministic: same input, same chunks.
    """
    title_match = re.search(r"(?m)^#\s+(.+)$", text)
    title = title_match.group(1).strip() if title_match else source

    parts = re.split(r"(?m)^(#{1,6}\s+.*)$", text)
    sections: list[str] = []
    current = ""

    def _is_heading_only(s: str) -> bool:
        lines = [ln for ln in s.split("\n") if ln.strip()]
        return bool(lines) and all(_HEADING.match(ln.lstrip()) for ln in lines)

    for part in parts:
        part = part.strip()
        if not part:
            continue
        if _HEADING.match(part):
            if not current:
                current = part
            elif _is_heading_only(current):
                current = f"{current}\n{part}"  # title + subheading: keep going
            else:
                sections.append(current.strip())
                current = part
        else:
            current = f"{current}\n{part}" if current else part
    if current.strip():
        sections.append(current.strip())

    chunks: list[dict] = []

    def _emit(content: str, section_name: str) -> None:
        chunks.append({"source": source, "chunk_index": len(chunks),
                       "title": title, "section": section_name,
                       "content": content})

    for section in sections:
        heads = [ln for ln in section.split("\n") if _HEADING.match(ln.lstrip())]
        section_name = _heading_text(heads[-1]) if heads else title
        if len(section) <= CHUNK_TARGET_CHARS:
            _emit(section, section_name)
            continue
        sentences = re.split(r"(?<=[.!?])\s+", section)
        buf = ""
        for sentence in sentences:
            if len(buf) + len(sentence) + 1 > CHUNK_TARGET_CHARS and buf:
                _emit(buf, section_name)
                buf = buf[-CHUNK_OVERLAP_CHARS:]
            buf = f"{buf} {sentence}".strip()
        if buf:
            _emit(buf, section_name)
    return chunks


def embedding_text(chunk: dict) -> str:
    """What actually gets embedded: policy title and section, then the body."""
    return f"{chunk['title']} / {chunk['section']}\n\n{chunk['content']}"


# --------------------------------------------------------------------------
# Embeddings
# --------------------------------------------------------------------------
_client: AsyncOpenAI | None = None


def _openai() -> AsyncOpenAI:
    global _client
    if not config.OPENAI_API_KEY.strip():
        raise RuntimeError("OPENAI_API_KEY is not set; cannot embed text.")
    if _client is None:
        _client = AsyncOpenAI(api_key=config.OPENAI_API_KEY)
    return _client


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed texts in one batched call; returns vectors in input order."""
    resp = await _openai().embeddings.create(model=config.EMBEDDING_MODEL, input=texts)
    return [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]


def _vec(v: list[float]) -> str:
    """pgvector text literal, cast with ::vector in SQL (no numpy needed)."""
    return "[" + ",".join(f"{x:.7f}" for x in v) + "]"


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------
async def connect() -> psycopg.AsyncConnection:
    return await psycopg.AsyncConnection.connect(config.DATABASE_URL)


async def ensure_schema(conn: psycopg.AsyncConnection) -> None:
    """Create or upgrade the policy_chunks table. Idempotent.

    No vector index on purpose: a few dozen chunks scan exactly in well under
    a millisecond, and exact search never misses the true nearest neighbour.
    (An ivfflat index built on an empty table and probed one list at a time
    can.) Revisit with HNSW past roughly 10k chunks.
    """
    dim = config.EMBEDDING_DIM
    await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    await conn.execute(f"""
        CREATE TABLE IF NOT EXISTS policy_chunks (
            id SERIAL PRIMARY KEY,
            source TEXT NOT NULL,
            chunk_index INT NOT NULL,
            content TEXT NOT NULL,
            embedding vector({dim})
        )""")
    # Upgrades for tables created by the earlier scaffold.
    for ddl in (
        "ALTER TABLE policy_chunks ADD COLUMN IF NOT EXISTS title TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE policy_chunks ADD COLUMN IF NOT EXISTS section TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE policy_chunks ADD COLUMN IF NOT EXISTS doc_hash TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE policy_chunks ADD COLUMN IF NOT EXISTS tsv tsvector "
        "GENERATED ALWAYS AS (to_tsvector('english', content)) STORED",
        "DROP INDEX IF EXISTS policy_chunks_embedding_idx",
        "CREATE UNIQUE INDEX IF NOT EXISTS policy_chunks_source_idx "
        "ON policy_chunks (source, chunk_index)",
        "CREATE INDEX IF NOT EXISTS policy_chunks_tsv_idx ON policy_chunks USING gin (tsv)",
    ):
        await conn.execute(ddl)
    await conn.commit()


async def index_document(conn: psycopg.AsyncConnection, source: str, text: str,
                         *, force: bool = False) -> tuple[int, bool]:
    """Chunk, embed, and store one document. Returns (chunk_count, changed).

    Skips the OpenAI call entirely when the document's hash is unchanged, so
    re-running the seed (or seeding on every deploy) costs nothing.
    """
    doc_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    row = await (await conn.execute(
        "SELECT doc_hash, count(*) FROM policy_chunks WHERE source = %s GROUP BY doc_hash",
        (source,))).fetchone()
    if row and row[0] == doc_hash and not force:
        return row[1], False

    chunks = chunk_text(text, source)
    vectors = await embed_texts([embedding_text(c) for c in chunks])
    async with conn.transaction():
        await conn.execute("DELETE FROM policy_chunks WHERE source = %s", (source,))
        async with conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO policy_chunks "
                "(source, chunk_index, title, section, content, doc_hash, embedding) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::vector)",
                [(c["source"], c["chunk_index"], c["title"], c["section"],
                  c["content"], doc_hash, _vec(v)) for c, v in zip(chunks, vectors)])
    return len(chunks), True


async def index_all(conn: psycopg.AsyncConnection, *, force: bool = False) -> dict:
    """Index every seed policy and drop rows for policies that were removed."""
    docs = list(iter_seed_documents())
    report = {"indexed": [], "unchanged": [], "removed": []}
    for source, text in docs:
        n, changed = await index_document(conn, source, text, force=force)
        report["indexed" if changed else "unchanged"].append((source, n))
    keep = [s for s, _ in docs]
    cur = await conn.execute(
        "DELETE FROM policy_chunks WHERE NOT (source = ANY(%s)) RETURNING source", (keep,))
    report["removed"] = sorted({r[0] for r in await cur.fetchall()})
    await conn.commit()
    return report


def iter_seed_documents() -> Iterable[tuple[str, str]]:
    """Yield (source_filename, text) for every policy in config.SEED_DIR.

    Fails loudly when no documents are found: a missing or mis-mounted seed
    directory must not produce an empty index that escalates every question.
    """
    paths = sorted(config.SEED_DIR.glob("*.md"))
    if not paths:
        raise FileNotFoundError(
            f"No policy documents found in {config.SEED_DIR}. "
            "Set SEED_DIR or check that data/seed_policies was copied.")
    for path in paths:
        yield path.name, path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# Retrieval
# --------------------------------------------------------------------------
@dataclass
class Hit:
    chunk_id: str          # "source#index", what answers cite
    source: str
    title: str
    section: str
    content: str
    similarity: float      # cosine similarity to the question, 0..1
    vector_rank: int | None
    keyword_rank: int | None
    rrf: float             # fused rank score used for ordering


RRF_K = 60  # standard reciprocal-rank-fusion constant
# Keyword ranks count half as much as vector ranks. Measured on
# data/eval/retrieval.json: weight 0 (vector only) put the right policy in
# the top 3 for 20/22 questions; any weight from 0.25 to 0.75 gave 22/22 and
# 17/22 at rank 1; full weight (1.0) dropped rank-1 to 16/22, because OR-ed
# common words ("delivery", "late") match many policies. 0.5 is the middle
# of that plateau, not a single best point on a 22-question set.
KEYWORD_WEIGHT = 0.5


async def search(conn: psycopg.AsyncConnection, query: str, top_k: int = 5,
                 candidates: int = 20) -> list[Hit]:
    """Hybrid retrieval: vector similarity + keyword match, fused by rank.

    Vector search finds paraphrases ("my baby triceratops was late" ->
    on-time guarantee); keyword search catches exact terms embeddings blur
    ("48 hours", "Large Flyer Permit"). Reciprocal rank fusion combines the
    two orderings without having to make their scores comparable.
    """
    qvec = _vec((await embed_texts([query]))[0])
    cols = "id, source, chunk_index, title, section, content, 1 - (embedding <=> %s::vector) AS sim"

    vec_rows = await (await conn.execute(
        f"SELECT {cols} FROM policy_chunks ORDER BY embedding <=> %s::vector LIMIT %s",
        (qvec, qvec, candidates))).fetchall()

    # OR the question's lexemes together: a natural-language question rarely
    # has every word in one chunk, so an AND query would usually match nothing.
    kw_rows = await (await conn.execute(
        f"""SELECT {cols} FROM policy_chunks,
              (SELECT to_tsquery('english', array_to_string(
                   tsvector_to_array(to_tsvector('english', %s)), ' | ')) AS q) s
            WHERE tsv @@ s.q
            ORDER BY ts_rank_cd(tsv, s.q) DESC LIMIT %s""",
        (qvec, query, candidates))).fetchall()

    merged: dict[int, Hit] = {}
    for kind, rows in (("vector", vec_rows), ("keyword", kw_rows)):
        for rank, (rid, source, idx, title, section, content, sim) in enumerate(rows, 1):
            hit = merged.get(rid)
            if hit is None:
                hit = merged[rid] = Hit(f"{source}#{idx}", source, title, section,
                                        content, float(sim), None, None, 0.0)
            if kind == "vector":
                hit.vector_rank = rank
                hit.rrf += 1.0 / (RRF_K + rank)
            else:
                hit.keyword_rank = rank
                hit.rrf += KEYWORD_WEIGHT / (RRF_K + rank)
    return sorted(merged.values(), key=lambda h: h.rrf, reverse=True)[:top_k]


# --------------------------------------------------------------------------
# Confidence gate
# --------------------------------------------------------------------------
Decision = Literal["answer", "clarify", "escalate"]


def gate(hits: list[Hit]) -> tuple[Decision, float]:
    """Decide what to do from the best cosine similarity among the hits.

    The gate uses similarity, not the RRF score: RRF only says how chunks rank
    against each other, and the top-ranked chunk exists even for "what's the
    weather in Paris?". Similarity says how close the best chunk actually is.

      >= RAG_ANSWER_THRESHOLD    answer from the retrieved chunks
      >= RAG_ESCALATE_THRESHOLD  ask a clarifying question
      below                      out of scope: escalate to a human
    """
    best = max((h.similarity for h in hits), default=0.0)
    if best >= config.RAG_ANSWER_THRESHOLD:
        return "answer", best
    if best >= config.RAG_ESCALATE_THRESHOLD:
        return "clarify", best
    return "escalate", best
