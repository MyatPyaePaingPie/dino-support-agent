"""The one way this backend calls a chat model.

Every LLM call goes through complete_json(), so timeouts, retries, model
fallback, and cost accounting cannot be forgotten at any single call site.

  primary model -> retry on transient errors (429, 5xx, timeout, network)
                -> fallback model -> LLMUnavailable
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field

import openai
from openai import AsyncOpenAI

from . import config

TRANSIENT = (openai.RateLimitError, openai.APITimeoutError,
             openai.APIConnectionError, openai.InternalServerError)
PRIMARY_ATTEMPTS = 2


class LLMUnavailable(RuntimeError):
    """Both the primary and the fallback model failed."""


@dataclass
class LLMCall:
    """What the observability drawer shows for one LLM call."""
    model: str
    latency_ms: int
    tokens_in: int
    tokens_out: int
    reasoning_tokens: int
    cost_usd: float
    fell_back: bool = False
    errors: list[str] = field(default_factory=list)  # transient errors absorbed on the way


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    price_in, price_out = config.PRICES_PER_1M.get(model, (0.0, 0.0))
    return (tokens_in * price_in + tokens_out * price_out) / 1_000_000


_client: AsyncOpenAI | None = None


def _openai() -> AsyncOpenAI:
    global _client
    if _client is None:
        # max_retries=0: retries and fallback are handled here, visibly.
        _client = AsyncOpenAI(api_key=config.OPENAI_API_KEY, max_retries=0,
                              timeout=config.LLM_TIMEOUT_S)
    return _client


async def _with_fallback(request) -> tuple[object, LLMCall]:
    """Run request(model) through primary retries, then the fallback model.

    request is an async function of the model name that returns an OpenAI
    chat completion. Shared by complete_json and complete_tools so there is
    exactly one retry/fallback policy in the codebase.
    """
    errors: list[str] = []
    skip_primary = False
    plan = [(config.LLM_MODEL, False)] * PRIMARY_ATTEMPTS + [(config.LLM_FALLBACK_MODEL, True)]
    for attempt, (model, is_fallback) in enumerate(plan):
        if skip_primary and not is_fallback:
            continue
        started = time.monotonic()
        try:
            resp = await request(model)
        except TRANSIENT as exc:
            errors.append(f"{model}: {type(exc).__name__}")
            if attempt < len(plan) - 1 and not is_fallback:
                await asyncio.sleep(0.4 * (2 ** attempt) + random.uniform(0, 0.2))
            continue
        except openai.APIStatusError as exc:  # 4xx: retrying the same request will not help
            errors.append(f"{model}: HTTP {exc.status_code}")
            if is_fallback:
                break
            skip_primary = True  # go straight to the fallback model
            continue
        usage = resp.usage
        details = getattr(usage, "completion_tokens_details", None)
        return resp, LLMCall(
            model=model,
            latency_ms=int((time.monotonic() - started) * 1000),
            tokens_in=usage.prompt_tokens,
            tokens_out=usage.completion_tokens,
            reasoning_tokens=getattr(details, "reasoning_tokens", 0) or 0,
            cost_usd=cost_usd(model, usage.prompt_tokens, usage.completion_tokens),
            fell_back=is_fallback,
            errors=errors,
        )
    raise LLMUnavailable("; ".join(errors) or "no attempt succeeded")


async def complete_json(messages: list[dict], schema: dict, name: str) -> tuple[dict, LLMCall]:
    """Get a strict-JSON completion, with retries and fallback.

    Returns (parsed_json, call_record). Raises LLMUnavailable when every
    attempt failed, so the caller can show a graceful fallback message.
    """
    resp, call = await _with_fallback(lambda model: _openai().chat.completions.create(
        model=model,
        reasoning_effort=config.LLM_REASONING_EFFORT,
        messages=messages,
        response_format={"type": "json_schema",
                         "json_schema": {"name": name, "strict": True, "schema": schema}},
    ))
    return json.loads(resp.choices[0].message.content), call


async def complete_tools(messages: list[dict], tools: list[dict]) -> tuple[dict, LLMCall]:
    """One step of the agent loop: the model either calls tools or answers.

    Returns (assistant_message_as_dict, call_record). The dict can be
    appended to messages as-is for the next step.
    """
    resp, call = await _with_fallback(lambda model: _openai().chat.completions.create(
        model=model,
        reasoning_effort=config.LLM_AGENT_REASONING_EFFORT,
        messages=messages,
        tools=tools,
        parallel_tool_calls=True,
    ))
    msg = resp.choices[0].message
    out: dict = {"role": "assistant", "content": msg.content or ""}
    if msg.tool_calls:
        out["tool_calls"] = [{"id": tc.id, "type": "function",
                              "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                             for tc in msg.tool_calls]
    return out, call
