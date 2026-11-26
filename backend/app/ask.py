"""Ask the knowledge base one question and see what retrieval and the gate do.

    python -m app.ask "My hatchling arrived late, can I get a refund?"

Prints the gate decision, the best similarity, and the top chunks with their
vector and keyword ranks. A debugging window into RAG; no answer is generated.
"""

from __future__ import annotations

import asyncio
import sys
import textwrap

from . import config, rag


async def main(question: str) -> None:
    async with await rag.connect() as conn:
        hits = await rag.search(conn, question, top_k=3)
    decision, best = rag.gate(hits)
    print(f"\nQ: {question}")
    print(f"gate: {decision.upper()}  (best similarity {best:.3f}; answer >= "
          f"{config.RAG_ANSWER_THRESHOLD}, escalate < {config.RAG_ESCALATE_THRESHOLD})\n")
    for i, h in enumerate(hits, 1):
        ranks = f"vector #{h.vector_rank or '-'}, keyword #{h.keyword_rank or '-'}"
        print(f"{i}. [{h.chunk_id}] {h.title} / {h.section}")
        print(f"   similarity {h.similarity:.3f} | {ranks}")
        body = " ".join(ln for ln in h.content.splitlines() if not ln.startswith("#"))
        print(textwrap.indent(textwrap.fill(body, 88), "   "), "\n")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit('usage: python -m app.ask "your question"')
    asyncio.run(main(" ".join(sys.argv[1:])), loop_factory=asyncio.SelectorEventLoop)
