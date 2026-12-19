"""Per-tenant token-bucket rate limiting and noisy-neighbor isolation tests."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from auth_tokens import SignedTokens
from herbie.config import Settings
from herbie.main import create_app
from herbie.tenancy.fleet import FleetTransaction, PostgresFleet
from herbie.tenancy.ratelimit import TenantRateLimiter

_DSN = "postgresql://herbie_api@postgres.invalid/herbie"
_TENANT_A = UUID(int=101)
_TENANT_B = UUID(int=202)


def test_token_bucket_enforces_burst_and_refills_over_time() -> None:
    now = 100.0
    limiter = TenantRateLimiter(requests_per_minute=60, burst=2, clock=lambda: now)

    assert limiter.check(_TENANT_A) is None
    assert limiter.check(_TENANT_A) is None
    retry_after = limiter.check(_TENANT_A)
    assert retry_after == 1

    now += 1.0
    assert limiter.check(_TENANT_A) is None
    assert limiter.check(_TENANT_A) == 1


def test_token_bucket_isolates_tenants() -> None:
    now = 50.0
    limiter = TenantRateLimiter(requests_per_minute=60, burst=1, clock=lambda: now)

    assert limiter.check(_TENANT_A) is None
    assert limiter.check(_TENANT_A) == 1
    # Tenant B keeps its own full bucket while Tenant A is throttled.
    assert limiter.check(_TENANT_B) is None


def test_token_bucket_disabled_and_validation() -> None:
    disabled = TenantRateLimiter(requests_per_minute=0, burst=1)
    assert disabled.check(_TENANT_A) is None
    assert disabled.check(_TENANT_A) is None

    with pytest.raises(ValueError, match="non-negative"):
        TenantRateLimiter(requests_per_minute=-1, burst=1)
    with pytest.raises(ValueError, match="at least 1"):
        TenantRateLimiter(requests_per_minute=60, burst=0)


def test_api_rate_limits_noisy_tenant_without_blocking_other_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tokens = SignedTokens()

    @asynccontextmanager
    async def fake_transaction(
        self: PostgresFleet, principal: object, tenant_id: UUID, *, write: bool = False
    ) -> AsyncIterator[FleetTransaction]:
        tx = MagicMock(spec=FleetTransaction)
        tx.tenant_id = tenant_id
        tx.sites = AsyncMock(return_value=[])
        yield tx

    monkeypatch.setattr(PostgresFleet, "transaction", fake_transaction)
    app = create_app(
        Settings(
            environment="test",
            database_url=SecretStr(_DSN),
            oidc_issuer=tokens.issuer,
            oidc_audience=tokens.audience,
            oidc_public_key=tokens.public_key,
            tenant_rate_limit_per_minute=60,
            tenant_rate_limit_burst=2,
            _env_file=None,
        )
    )
    headers = {"Authorization": f"Bearer {tokens.issue()}"}

    with TestClient(app) as client:
        assert client.get(f"/api/v1/tenants/{_TENANT_A}/sites", headers=headers).status_code == 200
        assert client.get(f"/api/v1/tenants/{_TENANT_A}/sites", headers=headers).status_code == 200

        throttled = client.get(f"/api/v1/tenants/{_TENANT_A}/sites", headers=headers)
        assert throttled.status_code == 429
        assert int(throttled.headers["Retry-After"]) >= 1
        assert throttled.json()["detail"] == "Tenant rate limit exceeded"

        # A second tenant on the same API instance is unaffected.
        other = client.get(f"/api/v1/tenants/{_TENANT_B}/sites", headers=headers)
        assert other.status_code == 200
