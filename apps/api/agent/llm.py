"""Model layer: one small interface, a Groq implementation, an Anthropic implementation and a
failover chain (spec/agent.md section 8). Fakes for tests live in apps/api/agent_testing/fakes.py.

Keys come from the environment only (GROQ_API_KEY, ANTHROPIC_API_KEY); a missing key disables that
model and only a boolean is ever reported. Nothing here logs prompts, responses or keys.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Sequence

from . import config

logger = logging.getLogger(__name__)


class ModelError(Exception):
    """A model call failed (timeout, provider error, disabled, bad output). No secrets in the message.
    `reason` is "rate_limited" for a provider rate limit (HTTP 429), else "error"."""

    reason = "error"


class RateLimitError(ModelError):
    """The provider answered a rate limit or quota error (HTTP 429). The chain raises it when a rate limit was the cause."""

    reason = "rate_limited"


def is_rate_limit(exc: BaseException) -> bool:
    """True for a provider rate-limit error, whichever SDK raised it (status code 429 or a class named RateLimitError)."""
    return getattr(exc, "status_code", None) == 429 or type(exc).__name__ == "RateLimitError"


@dataclass
class LLMRequest:
    role: str                                   # "router" | "writer" | "summary"
    system: str
    messages: List[Dict[str, str]]
    max_tokens: int = 900
    timeout_s: float = config.WRITER_MODEL_TIMEOUT_SECONDS
    temperature: Optional[float] = None
    json_schema: Optional[Dict[str, Any]] = None
    json_object: bool = False                   # JSON mode without a schema: the caller validates and normalises the fields (router, B1)
    schema_name: str = "result"
    reasoning_effort: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)   # never sent; lets test fakes see structured inputs


@dataclass
class LLMResponse:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    ms: float = 0.0

    def json(self) -> Dict[str, Any]:
        try:
            value = json.loads(self.text)
        except ValueError as e:
            raise ModelError("model did not return valid JSON") from e
        if not isinstance(value, dict):
            raise ModelError("model JSON was not an object")
        return value


class ChatModel(Protocol):
    name: str

    @property
    def enabled(self) -> bool: ...

    async def complete(self, req: LLMRequest) -> LLMResponse: ...


class GroqModel:
    """Groq chat completions. Router calls use strict json_schema structured output, which Groq
    documents for openai/gpt-oss-20b and -120b (verified 2026-12-19)."""

    provider = "groq"

    def __init__(self, name: str):
        self.name = name
        self._client = None

    @property
    def enabled(self) -> bool:
        return bool(os.getenv("GROQ_API_KEY"))

    def _get_client(self):
        if self._client is None:
            from groq import AsyncGroq   # lazy: tests never build a real client
            self._client = AsyncGroq(api_key=os.getenv("GROQ_API_KEY"))
        return self._client

    async def complete(self, req: LLMRequest) -> LLMResponse:
        if not self.enabled:
            raise ModelError("groq disabled: no key configured")
        kwargs: Dict[str, Any] = {
            "model": self.name,
            "messages": [{"role": "system", "content": req.system}] + list(req.messages),
            "max_tokens": req.max_tokens,
            "timeout": req.timeout_s,
        }
        if req.temperature is not None:
            kwargs["temperature"] = req.temperature
        if req.json_object and req.json_schema is None:
            kwargs["response_format"] = {"type": "json_object"}
        if req.json_schema is not None:
            kwargs["response_format"] = {"type": "json_schema", "json_schema": {
                "name": req.schema_name, "strict": True, "schema": req.json_schema}}
        if req.reasoning_effort:
            kwargs["extra_body"] = {"reasoning_effort": req.reasoning_effort}
        t0 = time.perf_counter()
        try:
            resp = await self._get_client().chat.completions.create(**kwargs)
        except Exception as e:
            if is_rate_limit(e):
                raise RateLimitError(f"groq call failed: {type(e).__name__}") from e
            raise ModelError(f"groq call failed: {type(e).__name__}") from e
        choice = resp.choices[0]
        text = (choice.message.content or "").strip()
        usage = getattr(resp, "usage", None)
        # D6b: a reply cut off by the token limit (reasoning tokens count against it) is a failed attempt, never a draft.
        if getattr(choice, "finish_reason", None) == "length":
            raise ModelError("groq response was cut off by the token limit")
        if not text:
            raise ModelError("groq returned an empty answer")
        return LLMResponse(text, self.name, getattr(usage, "prompt_tokens", 0) or 0,
                           getattr(usage, "completion_tokens", 0) or 0, (time.perf_counter() - t0) * 1000)


class AnthropicModel:
    """Claude via the anthropic SDK (the retry writer). Disabled without ANTHROPIC_API_KEY. The SDK is
    imported on first use, so a machine that cannot load it (Windows Application Control blocks
    jiter's DLL here) still starts the agent and simply fails over to the safe template."""

    provider = "anthropic"

    def __init__(self, name: str):
        self.name = name
        self._client = None

    @property
    def enabled(self) -> bool:
        return bool(os.getenv("ANTHROPIC_API_KEY"))

    def _get_client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
        return self._client

    async def complete(self, req: LLMRequest) -> LLMResponse:
        if not self.enabled:
            raise ModelError("anthropic disabled: no key configured")
        t0 = time.perf_counter()
        try:
            client = self._get_client()
            # No forced tool choice and no sampling parameters: Sonnet 5.5 rejects both (agent.md section 8).
            resp = await client.messages.create(
                model=self.name, max_tokens=req.max_tokens, system=req.system,
                messages=list(req.messages), timeout=req.timeout_s)
        except Exception as e:
            if is_rate_limit(e):
                raise RateLimitError(f"anthropic call failed: {type(e).__name__}") from e
            raise ModelError(f"anthropic call failed: {type(e).__name__}") from e
        text = "".join(getattr(b, "text", "") for b in resp.content).strip()
        if getattr(resp, "stop_reason", None) == "max_tokens":
            raise ModelError("anthropic response was cut off by the token limit")
        if not text:
            raise ModelError("anthropic returned an empty answer")
        usage = getattr(resp, "usage", None)
        return LLMResponse(text, self.name, getattr(usage, "input_tokens", 0) or 0,
                           getattr(usage, "output_tokens", 0) or 0, (time.perf_counter() - t0) * 1000)


@dataclass
class ChainResult:
    response: LLMResponse
    attempts: List[Dict[str, Any]]


class ModelChain:
    """Try models in order; the first that answers wins. A cut-off or empty reply raises ModelError and
    counts as a failed attempt, so the next model is tried. `start` is the compose attempt number
    (0 first try, 1 the verifier-driven regeneration): it never skips a model, so a regeneration
    starts at the primary model again and only then falls to the fallback (spec/agent.md D6c)."""

    def __init__(self, models: Sequence[ChatModel]):
        self.models = list(models)

    async def complete(self, req: LLMRequest, start: int = 0, accept: Optional[Any] = None) -> ChainResult:
        """`accept(response)` may raise ModelError (e.g. the output is not usable JSON): that counts as a failed attempt of this model."""
        attempts: List[Dict[str, Any]] = []
        limited = False
        order = list(self.models)
        for model in order:
            if not model.enabled:
                attempts.append({"model": model.name, "outcome": "disabled"})
                continue
            try:
                resp = await model.complete(req)
                if accept is not None:
                    accept(resp)
                attempts.append({"model": model.name, "outcome": "ok", "tokens_in": resp.tokens_in, "tokens_out": resp.tokens_out, "attempt": start})
                return ChainResult(resp, attempts)
            except ModelError as e:
                logger.warning("model %s failed: %s", model.name, e)
                limited = limited or e.reason == "rate_limited"
                attempts.append({"model": model.name, "outcome": "rate_limited" if e.reason == "rate_limited" else "error"})
        if limited:
            raise RateLimitError("all models in the chain failed or are disabled (a provider rate limit was the cause)")
        raise ModelError("all models in the chain failed or are disabled")


@dataclass
class Models:
    """The model roles of spec/agent.md section 8, as chains."""
    router: ModelChain
    simple_writer: ModelChain
    complex_writer: ModelChain
    summary: Optional[ModelChain] = None      # the rolling summary (small model); None = no summaries


def default_models() -> Models:
    return Models(
        router=ModelChain([GroqModel(config.ROUTER_MODEL), GroqModel(config.ROUTER_FALLBACK_MODEL), AnthropicModel(config.ROUTER_OUTAGE_MODEL)]),
        simple_writer=ModelChain([GroqModel(config.SIMPLE_WRITER_MODEL)]),
        complex_writer=ModelChain([GroqModel(config.COMPLEX_WRITER_MODEL), AnthropicModel(config.RETRY_WRITER_MODEL)]),
        summary=ModelChain([GroqModel(config.SUMMARY_MODEL)]),
    )
