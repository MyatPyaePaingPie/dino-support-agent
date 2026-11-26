-- Runs once, on first container start, via /docker-entrypoint-initdb.d.
-- The same DDL is mirrored in backend/app/rag.py ensure_schema() for
-- databases that already exist.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS policy_chunks (
    id SERIAL PRIMARY KEY,
    source TEXT NOT NULL,
    chunk_index INT NOT NULL,
    content TEXT NOT NULL,
    embedding vector(1536)
);

-- No vector index on purpose: a few dozen chunks scan exactly in well
-- under a millisecond, and exact search never misses the best match.
-- See ensure_schema() in backend/app/rag.py.
