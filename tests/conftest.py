from __future__ import annotations

from collections.abc import Iterator

import pytest

from backend.app.config import Settings, get_settings


@pytest.fixture(autouse=True)
def hermetic_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Ignore the developer's .env, and give both services a signing secret."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("HITL_APPROVAL_SECRET", "test-hitl-secret")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
