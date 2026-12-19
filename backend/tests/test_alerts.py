"""Tests for tenant-scoped fault and offline connector alerts."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from botocore.exceptions import EndpointConnectionError
from fastapi.testclient import TestClient
from pydantic import SecretStr

from auth_tokens import SignedTokens
from herbie.config import Settings
from herbie.main import create_app
from herbie.telemetry.contracts import ChargerStatus, MessageType, TelemetryEvent, TelemetryPayload
from herbie.telemetry.repository import StoredTelemetry, TelemetryRepository
from herbie.tenancy.fleet import Charger, Connector, FleetTransaction, PostgresFleet, Site

_DSN = "postgresql://herbie_api@postgres.invalid/herbie"
_TENANT_ID = UUID(int=1)
_OTHER_TENANT = UUID(int=2)
_SITE = Site(id=UUID(int=10), name="North Depot", power_limit_w=50_000, offline_alert_after_s=60)
_CHARGER = Charger(
    id=UUID(int=20),
    site_id=_SITE.id,
    name="Bay 1",
    power_limit_w=22_000,
    connectors=[Connector(id=1, power_limit_w=22_000)],
)


def _reading(
    *,
    tenant_id: UUID = _TENANT_ID,
    charger_id: UUID = _CHARGER.id,
    status: ChargerStatus = ChargerStatus.CHARGING,
    occurred_at: datetime,
) -> StoredTelemetry:
    event = TelemetryEvent(
        schema_version="1.0",
        message_id=uuid4(),
        message_type=MessageType.TELEMETRY_REPORTED,
        occurred_at=occurred_at,
        sent_at=occurred_at,
        boot_id=uuid4(),
        boot_started_at=occurred_at,
        sequence=1,
        tenant_id=tenant_id,
        charger_id=charger_id,
        connector_id=1,
        payload=TelemetryPayload(cumulative_energy_wh=500, power_w=7200, status=status),
    )
    topic = f"herbie/v1/tenants/{tenant_id}/chargers/{charger_id}/up/telemetry"
    return StoredTelemetry(event=event, topic=topic, received_at=occurred_at, fingerprint="0" * 64)


def _make_client(
    monkeypatch: pytest.MonkeyPatch,
    tokens: SignedTokens,
    *,
    sites: list[Site],
    chargers: list[Charger],
    readings: list[StoredTelemetry] | Exception,
) -> TestClient:
    @asynccontextmanager
    async def fake_transaction(
        self: PostgresFleet, principal: object, tenant_id: UUID, *, write: bool = False
    ) -> AsyncIterator[FleetTransaction]:
        tx = MagicMock(spec=FleetTransaction)
        tx.tenant_id = tenant_id
        tx.sites = AsyncMock(return_value=sites)
        tx.chargers = AsyncMock(return_value=chargers)
        yield tx

    monkeypatch.setattr(PostgresFleet, "transaction", fake_transaction)
    repo = MagicMock(spec=TelemetryRepository)
    if isinstance(readings, Exception):
        repo.list_latest_for_tenant = AsyncMock(side_effect=readings)
    else:
        repo.list_latest_for_tenant = AsyncMock(return_value=readings)

    app = create_app(
        Settings(
            environment="test",
            database_url=SecretStr(_DSN),
            oidc_issuer=tokens.issuer,
            oidc_audience=tokens.audience,
            oidc_public_key=tokens.public_key,
            _env_file=None,
        ),
        telemetry_repository=repo,
    )
    return TestClient(app)


def test_alerts_detects_faulted_and_offline_connectors(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = SignedTokens()
    stale_time = datetime.now(UTC) - timedelta(seconds=180)
    readings = [
        _reading(status=ChargerStatus.FAULTED, occurred_at=stale_time),
        _reading(tenant_id=_OTHER_TENANT, status=ChargerStatus.FAULTED, occurred_at=stale_time),
    ]
    client = _make_client(
        monkeypatch, tokens, sites=[_SITE], chargers=[_CHARGER], readings=readings
    )
    headers = {"Authorization": f"Bearer {tokens.issue()}"}

    with client:
        response = client.get(f"/api/v1/tenants/{_TENANT_ID}/alerts", headers=headers)

    assert response.status_code == 200
    items = response.json()["items"]
    assert {item["kind"] for item in items} == {"faulted", "offline"}
    assert all(item["charger_id"] == str(_CHARGER.id) for item in items)


def test_alerts_returns_empty_for_healthy_or_empty_fleet(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = SignedTokens()
    fresh = _reading(status=ChargerStatus.CHARGING, occurred_at=datetime.now(UTC))
    headers = {"Authorization": f"Bearer {tokens.issue()}"}

    with _make_client(
        monkeypatch, tokens, sites=[_SITE], chargers=[_CHARGER], readings=[fresh]
    ) as client:
        assert client.get(f"/api/v1/tenants/{_TENANT_ID}/alerts", headers=headers).json() == {
            "items": [],
            "next_cursor": None,
        }

    with _make_client(monkeypatch, tokens, sites=[_SITE], chargers=[], readings=[]) as empty_client:
        assert empty_client.get(f"/api/v1/tenants/{_TENANT_ID}/alerts", headers=headers).json() == {
            "items": [],
            "next_cursor": None,
        }


def test_alerts_returns_503_when_telemetry_store_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = SignedTokens()
    error = EndpointConnectionError(endpoint_url="http://dynamodb.invalid")
    headers = {"Authorization": f"Bearer {tokens.issue()}"}

    with _make_client(
        monkeypatch, tokens, sites=[_SITE], chargers=[_CHARGER], readings=error
    ) as client:
        response = client.get(f"/api/v1/tenants/{_TENANT_ID}/alerts", headers=headers)

    assert response.status_code == 503
