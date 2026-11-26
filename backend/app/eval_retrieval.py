"""Retrieval + confidence-gate eval.

    python -m app.eval_retrieval

Reports, for data/eval/retrieval.json:
  - hit@1 / hit@3: does an expected policy appear first / in the top 3?
  - the best-similarity distribution for in-scope vs out-of-scope questions,
    which is what the gate thresholds in config.py are chosen from;
  - gate outcomes with the current thresholds.
"""

from __future__ import annotations

import asyncio
import json

from . import config, rag

EVAL_FILE = config.REPO_ROOT / "data" / "eval" / "retrieval.json"


async def main() -> None:
    spec = json.loads(EVAL_FILE.read_text(encoding="utf-8"))
    rows = []
    async with await rag.connect() as conn:
        for kind in ("in_scope", "out_of_scope"):
            for case in spec[kind]:
                hits = await rag.search(conn, case["q"], top_k=3)
                decision, best = rag.gate(hits)
                rows.append({"kind": kind, "q": case["q"], "best": best, "decision": decision,
                             "top": [h.source for h in hits],
                             "expected": case.get("sources", [])})

    ins = [r for r in rows if r["kind"] == "in_scope"]
    outs = [r for r in rows if r["kind"] == "out_of_scope"]
    hit1 = sum(r["top"][0] in r["expected"] for r in ins)
    hit3 = sum(any(s in r["expected"] for s in r["top"]) for r in ins)
    print(f"retrieval  hit@1 {hit1}/{len(ins)}   hit@3 {hit3}/{len(ins)}")

    print("\nbest similarity, sorted (I = in scope, O = out of scope):")
    for r in sorted(rows, key=lambda r: r["best"], reverse=True):
        tag = "I" if r["kind"] == "in_scope" else "O"
        miss = "" if r["kind"] == "out_of_scope" or r["top"][0] in r["expected"] else "   <- top-1 miss: " + r["top"][0]
        print(f"  {r['best']:.3f} {tag} {r['decision']:8s} {r['q']}{miss}")

    in_esc = [r["q"] for r in ins if r["decision"] == "escalate"]
    out_ans = [r["q"] for r in outs if r["decision"] == "answer"]
    print(f"\ngate (answer >= {config.RAG_ANSWER_THRESHOLD}, escalate < {config.RAG_ESCALATE_THRESHOLD})")
    print(f"  in-scope answered  {sum(r['decision'] == 'answer' for r in ins)}/{len(ins)}, "
          f"clarify {sum(r['decision'] == 'clarify' for r in ins)}, wrongly escalated {len(in_esc)}")
    print(f"  out-of-scope escalated {sum(r['decision'] == 'escalate' for r in outs)}/{len(outs)}, "
          f"clarify {sum(r['decision'] == 'clarify' for r in outs)}, wrongly answered {len(out_ans)}")
    for q in in_esc:
        print(f"    in-scope escalated: {q}")
    for q in out_ans:
        print(f"    out-of-scope answered: {q}")


if __name__ == "__main__":
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
