from fastapi.testclient import TestClient

from backend.app.config import get_settings
from backend.app.main import create_app


def test_health_endpoint_ok(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "RunbookOps"
    assert payload["database"] == "skipped"
    get_settings.cache_clear()
