from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App
    app_env: Literal["local", "staging", "production", "test"] = "local"
    app_name: str = "RunbookOps"
    log_level: str = "INFO"

    # Database
    database_url: str = "postgresql://runbookops:runbookops_dev@localhost:5432/runbookops"

    # Multi-provider LLM & Embeddings
    llm_provider: Literal["gemini", "lmstudio", "openai", "anthropic"] = "gemini"
    llm_model: str = "gemini-2.5-flash"
    embedding_provider: Literal["gemini", "lmstudio", "openai"] = "gemini"
    embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768

    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    # LM Studio (OpenAI-compatible local server)
    lmstudio_base_url: str = "http://localhost:1234/v1"
    lmstudio_api_key: str = "lm-studio"
    lmstudio_llm_model: str = "local-model"
    lmstudio_embedding_model: str = "text-embedding-nomic-embed-text-v1.5"
    lmstudio_reasoning_effort: str | None = None  # "none" turns off thinking in models that have it

    # Reranker
    reranker_provider: Literal["flashrank", "none"] = "flashrank"

    # MCP Server & HITL
    mcp_server_url: str = "http://localhost:8001/mcp"
    hitl_approval_secret: str | None = None

    # Langfuse Observability
    langfuse_enabled: bool = True
    langfuse_host: str = "http://localhost:3001"
    langfuse_public_host: str = "http://localhost:3001"
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
