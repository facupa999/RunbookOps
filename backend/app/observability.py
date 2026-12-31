from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any, Protocol, runtime_checkable

from langfuse import Langfuse

from backend.app.config import Settings, get_settings
from backend.app.llm.chat import LLMUsage

logger = logging.getLogger(__name__)


@runtime_checkable
class ObservabilityTracer(Protocol):
    enabled: bool

    def get_trace_url(self, trace_id: str) -> str | None: ...

    def start_trace(
        self,
        trace_id: str,
        name: str,
        input_data: Any,
        metadata: dict[str, Any] | None = None,
    ) -> str | None: ...

    def record_span(
        self,
        trace_id: str,
        name: str,
        input_data: Any,
        output_data: Any,
        latency_ms: float,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

    def record_generation(
        self,
        trace_id: str,
        name: str,
        model: str,
        input_data: Any,
        output_data: Any,
        usage: LLMUsage | None = None,
    ) -> None: ...

    def flush(self) -> None: ...


class NoOpTracer:
    enabled = False

    def get_trace_url(self, trace_id: str) -> str | None:
        return None

    def start_trace(
        self,
        trace_id: str,
        name: str,
        input_data: Any,
        metadata: dict[str, Any] | None = None,
    ) -> str | None:
        return None

    def record_span(
        self,
        trace_id: str,
        name: str,
        input_data: Any,
        output_data: Any,
        latency_ms: float,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        return None

    def record_generation(
        self,
        trace_id: str,
        name: str,
        model: str,
        input_data: Any,
        output_data: Any,
        usage: LLMUsage | None = None,
    ) -> None:
        return None

    def flush(self) -> None:
        return None


class LangfuseTracer:
    """Fail-safe Langfuse v2 tracer recording traces, node spans, tokens, latency, and cost."""

    enabled = True

    def __init__(
        self,
        host: str,
        public_host: str,
        public_key: str,
        secret_key: str,
    ) -> None:
        self.public_host = public_host.rstrip("/")
        self._client = Langfuse(
            host=host,
            public_key=public_key,
            secret_key=secret_key,
        )

    def get_trace_url(self, trace_id: str) -> str:
        return f"{self.public_host}/trace/{trace_id}"

    def start_trace(
        self,
        trace_id: str,
        name: str,
        input_data: Any,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        try:
            self._client.trace(
                id=trace_id,
                name=name,
                input=input_data,
                metadata=metadata or {},
            )
        except Exception as exc:
            logger.warning("Langfuse start_trace failed (continuing): %s", exc)
        return self.get_trace_url(trace_id)

    def record_span(
        self,
        trace_id: str,
        name: str,
        input_data: Any,
        output_data: Any,
        latency_ms: float,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        try:
            meta = dict(metadata or {})
            meta["latency_ms"] = round(latency_ms, 2)
            self._client.span(
                trace_id=trace_id,
                name=name,
                input=input_data,
                output=output_data,
                metadata=meta,
            )
        except Exception as exc:
            logger.warning("Langfuse record_span failed (continuing): %s", exc)

    def record_generation(
        self,
        trace_id: str,
        name: str,
        model: str,
        input_data: Any,
        output_data: Any,
        usage: LLMUsage | None = None,
    ) -> None:
        try:
            usage_payload = None
            metadata: dict[str, Any] = {}
            if usage is not None:
                usage_payload = {
                    "input": usage.input_tokens,
                    "output": usage.output_tokens,
                    "total": usage.total_tokens,
                    "unit": "TOKENS",
                    "total_cost": usage.estimated_cost_usd,
                }
                metadata = {
                    "provider": usage.provider,
                    "latency_ms": usage.latency_ms,
                    "estimated_cost_usd": usage.estimated_cost_usd,
                }
            self._client.generation(
                trace_id=trace_id,
                name=name,
                model=model,
                input=input_data,
                output=output_data,
                usage=usage_payload,
                metadata=metadata,
            )
        except Exception as exc:
            logger.warning("Langfuse record_generation failed (continuing): %s", exc)

    def flush(self) -> None:
        try:
            self._client.flush()
        except Exception as exc:
            logger.warning("Langfuse flush failed (continuing): %s", exc)


@lru_cache
def _cached_langfuse_tracer(
    host: str, public_host: str, public_key: str, secret_key: str
) -> LangfuseTracer:
    return LangfuseTracer(
        host=host,
        public_host=public_host,
        public_key=public_key,
        secret_key=secret_key,
    )


def get_tracer(settings: Settings | None = None) -> ObservabilityTracer:
    cfg = settings or get_settings()
    if (
        not cfg.langfuse_enabled
        or cfg.app_env == "test"
        or not cfg.langfuse_public_key
        or not cfg.langfuse_secret_key
    ):
        return NoOpTracer()
    return _cached_langfuse_tracer(
        cfg.langfuse_host,
        cfg.langfuse_public_host,
        cfg.langfuse_public_key,
        cfg.langfuse_secret_key,
    )
