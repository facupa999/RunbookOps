from __future__ import annotations

import math
from typing import Protocol, runtime_checkable

from google import genai
from google.genai import types
from openai import AsyncOpenAI

from backend.app.config import Settings, get_settings


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0.0:
        return vec
    return [x / norm for x in vec]


@runtime_checkable
class EmbeddingProvider(Protocol):
    dim: int

    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class GeminiEmbeddingProvider:
    def __init__(self, api_key: str, model: str = "gemini-embedding-001", dim: int = 768) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required when EMBEDDING_PROVIDER=gemini")
        self._client = genai.Client(api_key=api_key)
        self.model = model
        self.dim = dim

    async def _embed(self, texts: list[str], task_type: str) -> list[list[float]]:
        if not texts:
            return []
        response = await self._client.aio.models.embed_content(
            model=self.model,
            contents=texts,
            config=types.EmbedContentConfig(
                task_type=task_type,
                output_dimensionality=self.dim,
            ),
        )
        return [_l2_normalize(list(emb.values)) for emb in response.embeddings]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts, task_type="RETRIEVAL_DOCUMENT")

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self._embed([text], task_type="RETRIEVAL_QUERY")
        return vectors[0]


class OpenAICompatibleEmbeddingProvider:
    """Supports both OpenAI Cloud and local LM Studio (OpenAI-compatible /v1/embeddings)."""

    def __init__(
        self,
        api_key: str,
        model: str,
        dim: int = 768,
        base_url: str | None = None,
        pass_dimensions: bool = True,
    ) -> None:
        self._client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self.model = model
        self.dim = dim
        self._pass_dimensions = pass_dimensions

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        kwargs: dict = {"model": self.model, "input": texts}
        if self._pass_dimensions:
            kwargs["dimensions"] = self.dim
        response = await self._client.embeddings.create(**kwargs)
        ordered = sorted(response.data, key=lambda item: item.index)
        vectors = [_l2_normalize(list(item.embedding)) for item in ordered]
        for vec in vectors:
            if len(vec) != self.dim:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {self.dim}, got {len(vec)} "
                    f"from model '{self.model}'. Load a {self.dim}-dim model (e.g. "
                    "nomic-embed-text-v1.5) or adjust EMBEDDING_DIM."
                )
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self.embed_documents([text])
        return vectors[0]


def get_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    cfg = settings or get_settings()
    if cfg.embedding_provider == "gemini":
        return GeminiEmbeddingProvider(
            api_key=cfg.gemini_api_key or "",
            model=cfg.embedding_model,
            dim=cfg.embedding_dim,
        )
    if cfg.embedding_provider == "lmstudio":
        return OpenAICompatibleEmbeddingProvider(
            api_key=cfg.lmstudio_api_key,
            model=cfg.lmstudio_embedding_model,
            dim=cfg.embedding_dim,
            base_url=cfg.lmstudio_base_url,
            pass_dimensions=False,
        )
    if cfg.embedding_provider == "openai":
        if not cfg.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when EMBEDDING_PROVIDER=openai")
        return OpenAICompatibleEmbeddingProvider(
            api_key=cfg.openai_api_key,
            model=cfg.embedding_model,
            dim=cfg.embedding_dim,
            pass_dimensions=True,
        )
    raise ValueError(f"Unsupported EMBEDDING_PROVIDER: {cfg.embedding_provider}")
