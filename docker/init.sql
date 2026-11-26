-- Runs once on first start of the local docker-compose database.
-- The table, keyword index and upgrades are owned by one place only:
-- backend/app/rag.py ensure_schema(), run by `python -m app.seed`.
CREATE EXTENSION IF NOT EXISTS vector;
