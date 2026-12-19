"""API foundation tests."""

from unittest.mock import AsyncMock, MagicMock

import pytest
import uvicorn
from fastapi.testclient import TestClient
from psycopg import AsyncConnection, OperationalError
from pydantic import SecretStr

from herbie import main
from herbie.config import Settings
from herbie.main import create_app
from herbie.tenancy.fleet import PostgresFleet

_TEST_DSN = "postgresql://herbie_api@postgres.invalid/herbie"


def test_liveness_identifies_the_running_service() -> None:
    app = create_app(Settings(environment="test", _env_file=None))

    with TestClient(app) as client:
        response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "api",
        "version": "0.1.0",
        "environment": "test",
    }


def test_readiness_is_explicit_about_foundation_state() -> None:
    app = create_app(Settings(environment="test", _env_file=None))

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_readiness_verifies_database_when_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = MagicMock(spec=AsyncConnection)
    connection.__aenter__.return_value = connection
    connection.set_isolation_level = AsyncMock()
    connection.execute = AsyncMock()
    monkeypatch.setattr(AsyncConnection, "connect", AsyncMock(return_value=connection))

    app = create_app(
        Settings(environment="test", database_url=SecretStr(_TEST_DSN), _env_file=None)
    )

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    connection.execute.assert_awaited_once_with("SELECT 1")


def test_readiness_returns_503_when_database_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail_ready(self: PostgresFleet) -> None:
        raise OperationalError("database down")

    monkeypatch.setattr(PostgresFleet, "check_ready", fail_ready)
    app = create_app(
        Settings(environment="test", database_url=SecretStr(_TEST_DSN), _env_file=None)
    )

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "service": "api",
        "version": "0.1.0",
        "environment": "test",
    }


def test_metadata_declares_protocol_and_phase() -> None:
    app = create_app(Settings(environment="test", _env_file=None))

    with TestClient(app) as client:
        response = client.get("/api/v1/meta")

    assert response.status_code == 200
    assert response.json() == {
        "name": "H.E.R.B.I.E.",
        "version": "0.1.0",
        "protocol": "simplified-mqtt-v1",
        "phase": "foundation",
    }


def test_console_runner_uses_typed_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(*args: object, **kwargs: object) -> None:
        captured["args"] = args
        captured.update(kwargs)

    settings = Settings(api_host="0.0.0.0", api_port=9123, _env_file=None)
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(uvicorn, "run", fake_run)

    main.run()

    assert captured["args"] == ("herbie.main:app",)
    assert captured["host"] == "0.0.0.0"
    assert captured["port"] == 9123
    assert captured["log_config"] is None
