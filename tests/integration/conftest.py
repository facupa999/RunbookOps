"""Fixtures for tests that run against a real PostgreSQL + pgvector server.

TEST_DATABASE_URL must point to a server where the role can create databases. Every test gets its
own database, cloned from a migrated template and dropped afterwards.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
import uvicorn
from psycopg.conninfo import make_conninfo

from mcp_server.server import create_mcp_asgi_app
from scripts.seed_db import seed_database


@pytest.fixture(scope="session")
def server_url() -> str:
    url = os.getenv("TEST_DATABASE_URL")
    if url:
        return url
    if os.getenv("CI"):
        pytest.fail("TEST_DATABASE_URL is not set: these tests must not be skipped in CI")
    pytest.skip("TEST_DATABASE_URL is not set")


@pytest.fixture(scope="session")
def template_db(server_url: str) -> Iterator[str]:
    name = f"runbookops_tpl_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(server_url, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
        with psycopg.connect(make_conninfo(server_url, dbname=name)) as conn:
            for migration in sorted(Path("db/migrations").glob("*.sql")):
                conn.execute(migration.read_text(encoding="utf-8"))
        yield name
        admin.execute(f"DROP DATABASE {name}")


@pytest.fixture
def database_url(server_url: str, template_db: str) -> Iterator[str]:
    """A migrated and seeded database that only this test uses."""
    name = f"runbookops_t_{uuid.uuid4().hex[:8]}"
    url = make_conninfo(server_url, dbname=name)
    with psycopg.connect(server_url, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name} TEMPLATE {template_db}")
        try:
            asyncio.run(seed_database(url), loop_factory=asyncio.SelectorEventLoop)
            yield url
        finally:
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def mcp_url(database_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The real MCP server on a free port, sharing the test's database and approval secret."""
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("HITL_APPROVAL_SECRET", "integration-test-secret")
    server = uvicorn.Server(
        uvicorn.Config(create_mcp_asgi_app(), host="127.0.0.1", port=0, log_level="warning")
    )
    thread = threading.Thread(
        target=lambda: asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop),
        daemon=True,
    )
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("MCP server did not start")
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)
