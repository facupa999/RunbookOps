from __future__ import annotations

import json
import re
import time
from typing import Protocol, TypeVar, runtime_checkable

from anthropic import AsyncAnthropic
from google import genai
from google.genai import types
from openai import AsyncOpenAI
from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema

from backend.app.config import Settings, get_settings

T = TypeVar("T", bound=BaseModel)

# Approximate USD per 1M tokens (input, output) for observability cost tracking
_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "claude-3-5-haiku-latest": (0.80, 4.00),
    "claude-3-5-sonnet-latest": (3.00, 15.00),
}


class LLMUsage(BaseModel):
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    estimated_cost_usd: float = 0.0


def estimate_cost_usd(
    provider: str, model: str, input_tokens: int, output_tokens: int
) -> float:
    if provider == "lmstudio":
        return 0.0
    in_price, out_price = _MODEL_PRICING_PER_1M.get(model, (0.15, 0.60))
    cost = (input_tokens * in_price + output_tokens * out_price) / 1_000_000
    return round(cost, 6)


def _extract_json_str(raw: str) -> str:
    """Extract a JSON object from raw LLM text, stripping optional Markdown fences."""
    cleaned = raw.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


@runtime_checkable
class LLMProvider(Protocol):
    provider_name: str
    model_name: str

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> T: ...

    async def generate_text(self, system_prompt: str, user_prompt: str) -> str: ...


class GeminiLLMProvider:
    provider_name = "gemini"

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash") -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required when LLM_PROVIDER=gemini")
        self._client = genai.Client(api_key=api_key)
        self.model_name = model
        self.last_usage: LLMUsage | None = None

    def _record_usage(self, response, elapsed_ms: float) -> None:
        meta = getattr(response, "usage_metadata", None)
        in_tok = int(getattr(meta, "prompt_token_count", 0) or 0)
        out_tok = int(getattr(meta, "candidates_token_count", 0) or 0)
        tot_tok = int(getattr(meta, "total_token_count", in_tok + out_tok) or (in_tok + out_tok))
        self.last_usage = LLMUsage(
            provider=self.provider_name,
            model=self.model_name,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            latency_ms=round(elapsed_ms, 2),
            estimated_cost_usd=estimate_cost_usd(
                self.provider_name, self.model_name, in_tok, out_tok
            ),
        )

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> T:
        start = time.perf_counter()
        response = await self._client.aio.models.generate_content(
            model=self.model_name,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=schema,
                temperature=0.1,
            ),
        )
        self._record_usage(response, (time.perf_counter() - start) * 1000)
        raw = response.text or "{}"
        return schema.model_validate_json(_extract_json_str(raw))

    async def generate_text(self, system_prompt: str, user_prompt: str) -> str:
        start = time.perf_counter()
        response = await self._client.aio.models.generate_content(
            model=self.model_name,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.2,
            ),
        )
        self._record_usage(response, (time.perf_counter() - start) * 1000)
        return (response.text or "").strip()


class _EveryFieldRequired(GenerateJsonSchema):
    """A local model skips the optional fields, such as the parameters of a rollback."""

    def field_is_required(self, field, total) -> bool:
        return True


class OpenAICompatibleLLMProvider:
    """Supports both OpenAI Cloud and local LM Studio (/v1/chat/completions)."""

    def __init__(
        self,
        api_key: str,
        model: str,
        provider_name: str = "openai",
        base_url: str | None = None,
        reasoning_effort: str | None = None,
        timeout_s: float = 600,
    ) -> None:
        self._client = AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=timeout_s)
        self.model_name = model
        self.provider_name = provider_name
        self._options = {"reasoning_effort": reasoning_effort} if reasoning_effort else {}
        self.last_usage: LLMUsage | None = None

    def _record_usage(self, response, elapsed_ms: float) -> None:
        usage = getattr(response, "usage", None)
        in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
        out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
        tot_tok = int(getattr(usage, "total_tokens", in_tok + out_tok) or (in_tok + out_tok))
        self.last_usage = LLMUsage(
            provider=self.provider_name,
            model=self.model_name,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            latency_ms=round(elapsed_ms, 2),
            estimated_cost_usd=estimate_cost_usd(
                self.provider_name, self.model_name, in_tok, out_tok
            ),
        )

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> T:
        json_schema = schema.model_json_schema(schema_generator=_EveryFieldRequired)
        schema_json = json.dumps(json_schema, indent=2)
        strict_system = (
            f"{system_prompt}\n\n"
            "You MUST respond with ONLY a valid JSON object matching this JSON Schema "
            f"(no markdown prose outside JSON):\n{schema_json}"
        )
        start = time.perf_counter()
        response = await self._client.chat.completions.create(
            model=self.model_name,
            temperature=0.1,
            messages=[
                {"role": "system", "content": strict_system},
                {"role": "user", "content": user_prompt},
            ],
            response_format={
                "type": "json_schema",
                # OpenAI's strict mode does not accept the free-form `parameters` object.
                "json_schema": {"name": schema.__name__, "strict": False, "schema": json_schema},
            },
            **self._options,
        )
        self._record_usage(response, (time.perf_counter() - start) * 1000)
        raw = response.choices[0].message.content or "{}"
        return schema.model_validate_json(_extract_json_str(raw))

    async def generate_text(self, system_prompt: str, user_prompt: str) -> str:
        start = time.perf_counter()
        response = await self._client.chat.completions.create(
            model=self.model_name,
            temperature=0.2,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            **self._options,
        )
        self._record_usage(response, (time.perf_counter() - start) * 1000)
        return (response.choices[0].message.content or "").strip()


class AnthropicLLMProvider:
    provider_name = "anthropic"

    def __init__(self, api_key: str, model: str = "claude-3-5-haiku-latest") -> None:
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")
        self._client = AsyncAnthropic(api_key=api_key)
        self.model_name = model
        self.last_usage: LLMUsage | None = None

    def _record_usage(self, response, elapsed_ms: float) -> None:
        usage = getattr(response, "usage", None)
        in_tok = int(getattr(usage, "input_tokens", 0) or 0)
        out_tok = int(getattr(usage, "output_tokens", 0) or 0)
        self.last_usage = LLMUsage(
            provider=self.provider_name,
            model=self.model_name,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=in_tok + out_tok,
            latency_ms=round(elapsed_ms, 2),
            estimated_cost_usd=estimate_cost_usd(
                self.provider_name, self.model_name, in_tok, out_tok
            ),
        )

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
    ) -> T:
        schema_json = json.dumps(schema.model_json_schema(), indent=2)
        strict_system = (
            f"{system_prompt}\n\n"
            f"Respond ONLY with valid JSON matching this schema:\n{schema_json}"
        )
        start = time.perf_counter()
        response = await self._client.messages.create(
            model=self.model_name,
            max_tokens=1500,
            temperature=0.1,
            system=strict_system,
            messages=[{"role": "user", "content": user_prompt}],
        )
        self._record_usage(response, (time.perf_counter() - start) * 1000)
        raw = "".join(block.text for block in response.content if hasattr(block, "text"))
        return schema.model_validate_json(_extract_json_str(raw))

    async def generate_text(self, system_prompt: str, user_prompt: str) -> str:
        start = time.perf_counter()
        response = await self._client.messages.create(
            model=self.model_name,
            max_tokens=1500,
            temperature=0.2,
            system=system_prompt,
            messages=[{"role": "user", "content": user_prompt}],
        )
        self._record_usage(response, (time.perf_counter() - start) * 1000)
        return "".join(block.text for block in response.content if hasattr(block, "text")).strip()


def get_llm_provider(settings: Settings | None = None) -> LLMProvider:
    cfg = settings or get_settings()
    if cfg.llm_provider == "gemini":
        return GeminiLLMProvider(api_key=cfg.gemini_api_key or "", model=cfg.llm_model)
    if cfg.llm_provider == "lmstudio":
        return OpenAICompatibleLLMProvider(
            api_key=cfg.lmstudio_api_key,
            model=cfg.lmstudio_llm_model,
            provider_name="lmstudio",
            base_url=cfg.lmstudio_base_url,
            reasoning_effort=cfg.lmstudio_reasoning_effort,
            # One diagnosis took 9 minutes on a laptop. At 10 the SDK would give up and start over.
            timeout_s=1800,
        )
    if cfg.llm_provider == "openai":
        if not cfg.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when LLM_PROVIDER=openai")
        return OpenAICompatibleLLMProvider(
            api_key=cfg.openai_api_key,
            model=cfg.llm_model,
            provider_name="openai",
        )
    if cfg.llm_provider == "anthropic":
        return AnthropicLLMProvider(api_key=cfg.anthropic_api_key or "", model=cfg.llm_model)
    raise ValueError(f"Unsupported LLM_PROVIDER: {cfg.llm_provider}")
