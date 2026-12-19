"""Tests for admin-only tenant offboarding JSON export."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from auth_tokens import SignedTokens
from herbie.config import Settings
from herbie.domain.billing import BillingStore
from herbie.domain.sessions import SessionStore
from herbie.main import create_app
from herbie.tenancy.fleet import (
    AdminRequiredError,
    Charger,
    Connector,
    FleetTransaction,
    PostgresFleet,
    Site,
    Tariff,
)

_DSN = "postgresql://herbie_api@postgres.invalid/herbie"
_TENANT_ID = UUID(int=1)
_SITE = Site(id=UUID(int=10), name="North Depot", power_limit_w=50_000)
_CHARGER = Charger(
    id=UUID(int=20),
    site_id=_SITE.id,
    name="Bay 1",
    power_limit_w=22_000,
    connectors=[Connector(id=1, power_limit_w=22_000)],
)
_TARIFF = Tariff(
    id=UUID(int=30),
    name="Standard",
    currency="USD",
    energy_minor_per_kwh=37,
    session_fee_minor=50,
    version=1,
)


def test_export_returns_scoped_tenant_bundle_for_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = SignedTokens()

    @asynccontextmanager
    async def fake_transaction(
        self: PostgresFleet, principal: object, tenant_id: UUID, *, write: bool = False
    ) -> AsyncIterator[FleetTransaction]:
        assert write is True
        tx = MagicMock(spec=FleetTransaction)
        tx.tenant_id = tenant_id
        tx.sites = AsyncMock(return_value=[_SITE])
        tx.chargers = AsyncMock(return_value=[_CHARGER])
        tx.tariffs = AsyncMock(return_value=[_TARIFF])
        yield tx

    monkeypatch.setattr(PostgresFleet, "transaction", fake_transaction)
    monkeypatch.setattr(SessionStore, "sessions", AsyncMock(return_value=[]))
    monkeypatch.setattr(BillingStore, "charges", AsyncMock(return_value=[]))
    monkeypatch.setattr(BillingStore, "invoices", AsyncMock(return_value=[]))

    app = create_app(
        Settings(
            environment="test",
            database_url=SecretStr(_DSN),
            oidc_issuer=tokens.issuer,
            oidc_audience=tokens.audience,
            oidc_public_key=tokens.public_key,
            _env_file=None,
        )
    )
    headers = {"Authorization": f"Bearer {tokens.issue()}"}

    with TestClient(app) as client:
        response = client.get(f"/api/v1/tenants/{_TENANT_ID}/export", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == str(_TENANT_ID)
    assert len(body["sites"]) == 1
    assert len(body["chargers"]) == 1
    assert len(body["tariffs"]) == 1
    assert body["sessions"] == []
    assert body["charges"] == []
    assert body["invoices"] == []


def test_export_requires_tenant_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = SignedTokens()

    @asynccontextmanager
    async def reject_viewer(
        self: PostgresFleet, principal: object, tenant_id: UUID, *, write: bool = False
    ) -> AsyncIterator[FleetTransaction]:
        if write:
            raise AdminRequiredError
        yield MagicMock(spec=FleetTransaction)

    monkeypatch.setattr(PostgresFleet, "transaction", reject_viewer)
    app = create_app(
        Settings(
            environment="test",
            database_url=SecretStr(_DSN),
            oidc_issuer=tokens.issuer,
            oidc_audience=tokens.audience,
            oidc_public_key=tokens.public_key,
            _env_file=None,
        )
    )
    headers = {"Authorization": f"Bearer {tokens.issue()}"}

    with TestClient(app) as client:
        response = client.get(f"/api/v1/tenants/{_TENANT_ID}/export", headers=headers)

    assert response.status_code == 403
