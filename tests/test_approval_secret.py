"""Neither service may run without a usable HITL secret."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import create_app
from mcp_server.server import create_mcp_asgi_app

PUBLISHED_SECRET = "change-me-in-prod-super-secret"
REAL_SECRET = "k" * 44


def start_api() -> None:
    get_settings.cache_clear()
    try:
        with TestClient(create_app()):
            pass
    finally:
        get_settings.cache_clear()


@pytest.fixture(autouse=True)
def unreachable_database(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none?connect_timeout=1")


@pytest.mark.parametrize("start", [start_api, create_mcp_asgi_app])
@pytest.mark.parametrize("app_env", ["local", "production"])
def test_refuses_to_start_without_a_secret(start, app_env, monkeypatch):
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.delenv("HITL_APPROVAL_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="HITL_APPROVAL_SECRET"):
        start()


@pytest.mark.parametrize("start", [start_api, create_mcp_asgi_app])
@pytest.mark.parametrize("secret", [PUBLISHED_SECRET, "short"])
def test_refuses_a_published_or_short_secret_in_production(start, secret, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("HITL_APPROVAL_SECRET", secret)
    with pytest.raises(RuntimeError, match="HITL_APPROVAL_SECRET"):
        start()


@pytest.mark.parametrize(
    ("app_env", "secret"), [("local", PUBLISHED_SECRET), ("production", REAL_SECRET)]
)
def test_mcp_server_starts_with_a_usable_secret(app_env, secret, monkeypatch):
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("HITL_APPROVAL_SECRET", secret)
    assert create_mcp_asgi_app() is not None
