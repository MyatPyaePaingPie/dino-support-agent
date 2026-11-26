"""End-to-end eval of grounded answers on data/eval/retrieval.json.

    python -m app.eval_answers          # summary + any failures
    python -m app.eval_answers -v       # also print every answer

Pass criteria:
  in scope      status "answered" AND at least one citation from an expected policy
  out of scope  status is not "answered" (escalated or clarify)
"""

from __future__ import annotations

import asyncio
import json
import sys
import textwrap

from . import config, grounding, rag

EVAL_FILE = config.REPO_ROOT / "data" / "eval" / "retrieval.json"


async def main(verbose: bool) -> None:
    spec = json.loads(EVAL_FILE.read_text(encoding="utf-8"))
    results, total_cost, fails, models = [], 0.0, [], {}
    async with await rag.connect() as conn:
        cases = [("in", c) for c in spec["in_scope"]] + [("out", c) for c in spec["out_of_scope"]]
        for kind, case in cases:
            r = await grounding.answer_from_policies(conn, case["q"])
            cost = (r.retrieval.embed_cost_usd if r.retrieval else 0) + (r.llm_call.cost_usd if r.llm_call else 0)
            total_cost += cost
            if r.llm_call:
                models[r.llm_call.model] = models.get(r.llm_call.model, 0) + 1
            cited = [h.source for h in r.citations]
            if kind == "in":
                ok = r.status == "answered" and any(s in case["sources"] for s in cited)
            else:
                ok = r.status != "answered"
            results.append((kind, ok))
            line = f"[{'PASS' if ok else 'FAIL'}] {kind:3s} {r.status:9s} {case['q']}"
            if not ok:
                fails.append(f"{line}\n      cited={cited} expected={case.get('sources', '-')} reason={r.reason}")
            if verbose:
                print(line)
                print(textwrap.indent(textwrap.fill(r.answer, 96), "      "))
                if cited:
                    print(f"      cites: {[h.chunk_id for h in r.citations]}")
    n_in = sum(k == "in" for k, _ in results)
    n_out = len(results) - n_in
    print(f"\nin scope:     {sum(ok for k, ok in results if k == 'in')}/{n_in} answered with an expected citation")
    print(f"out of scope: {sum(ok for k, ok in results if k == 'out')}/{n_out} not answered")
    print(f"total cost:   ${total_cost:.4f} for {len(results)} questions")
    # Which model actually answered: a silent fallback would otherwise make
    # this eval measure the wrong model (it did once, via a stale .env).
    print(f"models used:  {dict(sorted(models.items()))}")
    for f in fails:
        print(f)


if __name__ == "__main__":
    asyncio.run(main("-v" in sys.argv), loop_factory=asyncio.SelectorEventLoop)
