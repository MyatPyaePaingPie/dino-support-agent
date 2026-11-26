"""Load the policy documents into pgvector.

    python -m app.seed            # embed new or changed policies only
    python -m app.seed --force    # re-embed everything

Idempotent: unchanged documents are skipped by content hash, so running it
again (or on every deploy) costs nothing.
"""

from __future__ import annotations

import asyncio
import sys

from . import rag


async def main(force: bool) -> None:
    async with await rag.connect() as conn:
        await rag.ensure_schema(conn)
        report = await rag.index_all(conn, force=force)
        total = await (await conn.execute("SELECT count(*) FROM policy_chunks")).fetchone()
    for source, n in report["indexed"]:
        print(f"  embedded   {source} ({n} chunks)")
    for source, n in report["unchanged"]:
        print(f"  unchanged  {source} ({n} chunks)")
    for source in report["removed"]:
        print(f"  removed    {source}")
    print(f"policy_chunks rows: {total[0]}")


if __name__ == "__main__":
    # psycopg's async driver needs a selector event loop (Windows defaults to proactor).
    asyncio.run(main("--force" in sys.argv), loop_factory=asyncio.SelectorEventLoop)
