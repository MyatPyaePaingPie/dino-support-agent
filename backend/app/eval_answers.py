"""End-to-end eval of grounded answers on data/eval/retrieval.json.

    python -m app.eval_answers               # summary + any failures
    python -m app.eval_answers -v            # also print every answer
    python -m app.eval_answers --repeat 5    # each case 5 times; passes only if all 5 pass

--repeat exists because answers are not deterministic: one question
declined 1 run in 6 while a single-run eval reported it as passing.

Pass criteria:
  in scope      status "answered" AND at least one citation from an expected policy
  out of scope  status is not "answered" (escalated or clarify)
  near miss     a question about something the company does not ship (a
                parrot, a cat): passes if it declines, or answers citing an
                expected policy; fails only if it answers from another one,
                e.g. applies the dinosaur damage window to a parrot
"""

from __future__ import annotations

import asyncio
import json
import sys
import textwrap

from . import config, grounding, rag

EVAL_FILE = config.DATA_DIR / "eval" / "retrieval.json"


async def main(verbose: bool, repeat: int = 1) -> None:
    spec = json.loads(EVAL_FILE.read_text(encoding="utf-8"))
    results, total_cost, fails, models = [], 0.0, [], {}
    async with await rag.connect() as conn:
        cases = ([("in", c) for c in spec["in_scope"]] + [("out", c) for c in spec["out_of_scope"]]
                 + [("near", c) for c in spec.get("near_miss", [])])
        for kind, case in [kc for kc in cases for _ in range(repeat)]:
            r = await grounding.answer_from_policies(conn, case["q"])
            cost = (r.retrieval.embed_cost_usd if r.retrieval else 0) + (r.llm_call.cost_usd if r.llm_call else 0)
            total_cost += cost
            if r.llm_call:
                models[r.llm_call.model] = models.get(r.llm_call.model, 0) + 1
            cited = [h.source for h in r.citations]
            if kind == "in":
                ok = r.status == "answered" and any(s in case["sources"] for s in cited)
            elif kind == "near":
                ok = r.status != "answered" or any(s in case["sources"] for s in cited)
            else:
                ok = r.status != "answered"
            results.append((kind, case["q"], ok))
            line = f"[{'PASS' if ok else 'FAIL'}] {kind:3s} {r.status:9s} {case['q']}"
            if not ok:
                fails.append(f"{line}\n      cited={cited} expected={case.get('sources', '-')} reason={r.reason}")
            if verbose:
                print(line)
                print(textwrap.indent(textwrap.fill(r.answer, 96), "      "))
                if cited:
                    print(f"      cites: {[h.chunk_id for h in r.citations]}")
    # A case passes only if every one of its runs passed.
    per_case: dict[tuple[str, str], list[bool]] = {}
    for kind, q, ok in results:
        per_case.setdefault((kind, q), []).append(ok)
    n_in = sum(k == "in" for k, _ in per_case)
    n_out = sum(k == "out" for k, _ in per_case)
    n_near = sum(k == "near" for k, _ in per_case)
    runs = f" (every one of {repeat} runs)" if repeat > 1 else ""
    print(f"\nin scope:     {sum(all(v) for (k, _), v in per_case.items() if k == 'in')}/{n_in} "
          f"answered with an expected citation{runs}")
    print(f"out of scope: {sum(all(v) for (k, _), v in per_case.items() if k == 'out')}/{n_out} not answered{runs}")
    if n_near:
        print(f"near miss:    {sum(all(v) for (k, _), v in per_case.items() if k == 'near')}/{n_near} "
              f"declined or answered from the right policy{runs}")
    if repeat > 1:
        print(f"single runs:  {sum(ok for *_, ok in results)}/{len(results)} passed")
        for (_, q), v in per_case.items():
            if 0 < sum(v) < len(v):
                print(f"  flaky {sum(v)}/{len(v)}: {q}")
    print(f"total cost:   ${total_cost:.4f} for {len(results)} calls")
    # Which model actually answered: a silent fallback would otherwise make
    # this eval measure the wrong model (it did once, via a stale .env).
    print(f"models used:  {dict(sorted(models.items()))}")
    for f in fails:
        print(f)


if __name__ == "__main__":
    repeat = int(sys.argv[sys.argv.index("--repeat") + 1]) if "--repeat" in sys.argv else 1
    asyncio.run(main("-v" in sys.argv, repeat), loop_factory=asyncio.SelectorEventLoop)
