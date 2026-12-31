from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.agent.checkpointer import close_checkpointer, init_checkpointer
from backend.app.config import get_settings
from backend.app.db import check_db_health, db_lifespan, get_db_pool
from backend.app.routers.incidents import router as incidents_router
from backend.app.routers.rag import router as rag_router
from backend.app.schemas import HealthResponse
from backend.app.security import require_approval_secret


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    require_approval_secret(settings.hitl_approval_secret, settings.app_env)
    skip_db = settings.app_env == "test"
    async with db_lifespan(settings.database_url, skip_db=skip_db):
        database_url = None
        if not skip_db:
            try:
                get_db_pool()
                database_url = settings.database_url
            except RuntimeError:
                pass
        try:
            await init_checkpointer(database_url)
            yield
        finally:
            await close_checkpointer()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="SRE Incident Triage & Remediation Agent (Hybrid RAG + LangGraph HITL + MCP)",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    async def health() -> HealthResponse:
        if settings.app_env == "test":
            db_state = "skipped"
            overall = "ok"
        else:
            is_up = await check_db_health()
            db_state = "connected" if is_up else "disconnected"
            overall = "ok" if is_up else "degraded"

        return HealthResponse(
            status=overall,
            service=settings.app_name,
            environment=settings.app_env,
            database=db_state,
            llm_provider=settings.llm_provider,
            reranker_provider=settings.reranker_provider,
        )

    app.include_router(rag_router)
    app.include_router(incidents_router)

    return app


app = create_app()
