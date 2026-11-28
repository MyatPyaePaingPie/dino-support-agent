"""Grounded answers: retrieve -> gate -> generate with citations -> verify.

answer_from_policies() is the single place a policy answer is produced, for
chat now and for voice later (the voice model will call it as a tool and
read the verified answer out, instead of answering from its own memory).

Three safety nets, in order:
  1. the confidence gate (rag.gate) escalates questions no policy is close to;
  2. the model must answer ONLY from the retrieved chunks, and may declare
     the question not covered, or ask one clarifying question;
  3. every citation must be a chunk we actually retrieved, and an answer
     without citations is rejected. A failed check escalates to a human.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import psycopg

from . import config, llm, rag

Status = Literal["answered", "clarify", "escalated"]

ESCALATION_MESSAGE = (
    "I can't answer that from Dino Deliveries' support policies, so I'm passing "
    "it to a human agent who will follow up with you.")

SYSTEM_PROMPT = """You are the customer support assistant for Dino Deliveries, a company that ships live dinosaurs, hatchlings, and incubating eggs.

Answer ONLY from the policy sources provided in the user message. Rules:
- Every fact in your answer must come from the sources. Never use outside knowledge, and never invent numbers, fees, or time limits.
- List the id of every source you relied on in "citations", exactly as written (for example "on-time-guarantee.md#2"). Do not put ids in the answer text.
- If the sources do not contain the answer, set status to "not_covered" and leave citations empty. If you would have to say the sources "don't confirm" or "don't specify" something, that means not_covered: do not hedge.
- A rule written for eggs, animals, or shipments in general applies to every species Dino Deliveries ships, so a species not being named is not a reason for not_covered (an injury to a raptor is damage to an animal). Never stretch a policy to an animal, product, or service the sources exclude or do not cover: for a cat or a parrot, answer with the rule on what Dino Deliveries ships, not with rules meant for dinosaurs.
- Prefer answering with the general rule from the sources. Use "needs_clarification" only when no general answer is possible, and then ask one short clarifying question as the answer.
- You do not know anything about this customer's account or shipments here. If the question is about a specific shipment, explain the policy that applies and say you can check their shipment once their identity is verified.
- Write 2 to 4 plain, friendly sentences. Apply exceptions when the question mentions them (for example a declared natural disruption)."""

ANSWER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["status", "answer", "citations"],
    "properties": {
        "status": {"type": "string", "enum": ["answered", "needs_clarification", "not_covered"]},
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "string"}},
    },
}


@dataclass
class Retrieval:
    hits: list[rag.Hit]
    decision: rag.Decision
    best_similarity: float
    embed_cost_usd: float


@dataclass
class GroundedAnswer:
    status: Status
    answer: str
    citations: list[rag.Hit] = field(default_factory=list)
    reason: str = ""                 # why it escalated or asked to clarify
    retrieval: Retrieval | None = None
    llm_call: llm.LLMCall | None = None


# Five chunks, not three: in the eval, the chunk that answered "who looks
# after the animals during a meteor shower?" was the #1 vector match but
# ranked 4th after keyword fusion. Two more chunks cost ~200 input tokens.
GENERATION_TOP_K = 5


async def retrieve(conn: psycopg.AsyncConnection, question: str,
                   top_k: int = GENERATION_TOP_K) -> Retrieval:
    hits = await rag.search(conn, question, top_k=top_k)
    decision, best = rag.gate(hits)
    # One query embedding; roughly 4 characters per token is close enough here.
    embed_cost = llm.cost_usd(config.EMBEDDING_MODEL, max(1, len(question) // 4), 0)
    return Retrieval(hits, decision, best, embed_cost)


def _sources_block(hits: list[rag.Hit]) -> str:
    return "\n\n".join(f"[{h.chunk_id}] {h.title} / {h.section}\n{h.content}" for h in hits)


async def generate(question: str, retrieval: Retrieval, tier: str | None = None) -> GroundedAnswer:
    """Turn retrieved chunks into a verified answer, or escalate."""
    if retrieval.decision == "escalate":
        return GroundedAnswer("escalated", ESCALATION_MESSAGE, retrieval=retrieval,
                              reason=f"no policy is close enough (best similarity "
                                     f"{retrieval.best_similarity:.2f})")

    tier_line = f"Customer tier: {tier}\n\n" if tier else ""
    hint = ("" if retrieval.decision == "answer" else
            "Note: retrieval confidence is low; answer only if the sources clearly cover the question.\n\n")
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"{tier_line}{hint}Sources:\n\n{_sources_block(retrieval.hits)}"
                                    f"\n\nCustomer question: {question}"},
    ]
    data, call = await llm.complete_json(messages, ANSWER_SCHEMA, "grounded_answer")

    by_id = {h.chunk_id: h for h in retrieval.hits}
    if data["status"] == "not_covered":
        return GroundedAnswer("escalated", ESCALATION_MESSAGE, retrieval=retrieval, llm_call=call,
                              reason="the model found no answer in the retrieved policies")
    if data["status"] == "needs_clarification":
        return GroundedAnswer("clarify", data["answer"].strip(), retrieval=retrieval, llm_call=call,
                              reason="the question was too vague for the retrieved policies")

    cited = list(dict.fromkeys(data["citations"]))  # de-duplicate, keep order
    unknown = [c for c in cited if c not in by_id]
    if not cited or unknown:
        return GroundedAnswer("escalated", ESCALATION_MESSAGE, retrieval=retrieval, llm_call=call,
                              reason=("the answer cited nothing" if not cited else
                                      f"the answer cited sources it was not given: {unknown}"))
    return GroundedAnswer("answered", data["answer"].strip(),
                          citations=[by_id[c] for c in cited], retrieval=retrieval, llm_call=call)


async def answer_from_policies(conn: psycopg.AsyncConnection, question: str,
                               tier: str | None = None) -> GroundedAnswer:
    return await generate(question, await retrieve(conn, question), tier)
