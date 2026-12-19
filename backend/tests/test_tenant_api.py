"""Exercise tenant HTTP routes and scoped fleet/session transactions without services."""

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import cast
from unittest.mock import ANY, AsyncMock, MagicMock, Mock, call
from uuid import UUID

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from fastapi.testclient import TestClient
from psycopg import AsyncConnection, AsyncCursor, IsolationLevel, OperationalError, sql
from psycopg.errors import ForeignKeyViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import SecretStr, ValidationError

from auth_tokens import SignedTokens
from herbie.config import Settings
from herbie.domain.billing import Invoice, SessionCharge
from herbie.domain.sessions import (
    Allocation,
    CommandAck,
    PowerCommand,
    Session,
    SessionStore,
    StartSession,
)
from herbie.main import create_app
from herbie.telemetry.contracts import ChargerStatus, MessageType, TelemetryEvent, TelemetryPayload
from herbie.telemetry.repository import StoredTelemetry, TelemetryRepository
from herbie.tenancy.fleet import (
    AdminRequiredError,
    Charger,
    Connector,
    FleetConflictError,
    FleetRecord,
    PostgresFleet,
    Site,
    Tariff,
)

DSN = "postgresql://herbie_api@postgres.invalid/herbie"
TENANT_ID = UUID(int=1)
OTHER_TENANT_ID = UUID(int=2)
PRINCIPAL_ID = UUID(int=3)
ROOT = f"/api/v1/tenants/{TENANT_ID}"
LATEST = f"{ROOT}/chargers/latest"
NOW = datetime(2026, 1, 1, tzinfo=UTC)
SITE = Site(
    id=UUID(int=10),
    name="Depot",
    power_limit_w=180_000,
    maintenance_start=NOW,
    maintenance_end=NOW + timedelta(hours=1),
    offline_alert_after_s=600,
)
NEXT_SITE = Site(id=UUID(int=11), name="Workshop", power_limit_w=90_000)
CHARGER = Charger(
    id=UUID(int=20),
    site_id=SITE.id,
    name="Depot charger",
    power_limit_w=60_000,
    connectors=[Connector(id=number, power_limit_w=15_000) for number in range(1, 5)],
)
NEXT_CHARGER = Charger(
    id=UUID(int=21),
    site_id=NEXT_SITE.id,
    name="Workshop charger",
    power_limit_w=30_000,
    connectors=[Connector(id=5, power_limit_w=30_000)],
)
TARIFF = Tariff(
    id=UUID(int=30),
    name="Standard",
    currency="USD",
    energy_minor_per_kwh=35,
    session_fee_minor=50,
    version=3,
)
TARIFF_BODY = TARIFF.model_dump(mode="json", exclude={"version"})

type _Row = dict[str, object]
type _Params = tuple[object, ...]


@dataclass(frozen=True)
class _Statement:
    query: str | tuple[str, ...]
    params: _Params | list[_Params]
    rows: tuple[_Row, ...] = ()
    error: Exception | None = None


def _membership(role: str | None = "viewer", *, tenant_id: UUID = TENANT_ID) -> _Statement:
    rows: tuple[_Row, ...] = ()
    if role is not None:
        rows = ({"tenant_id": tenant_id, "principal_id": PRINCIPAL_ID, "access_role": role},)
    return _Statement(
        "SELECT * FROM control.resolve_membership(%s, %s, %s)",
        (SignedTokens.issuer, SignedTokens.subject, tenant_id),
        rows,
    )


def _set_tenant() -> _Statement:
    return _Statement("SELECT pg_catalog.set_config('app.tenant_id', %s, true)", (str(TENANT_ID),))


class _Postgres:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pending: deque[_Statement] = deque()
        self.connection = MagicMock(spec=AsyncConnection)
        self.connection.__aenter__.return_value = self.connection
        self.connection.execute.side_effect = self._execute
        self.cursor = MagicMock(spec=AsyncCursor)
        self.cursor.__aenter__.return_value = self.cursor
        self.cursor.executemany.side_effect = self._executemany
        self.connection.cursor.return_value = self.cursor
        self.connect = AsyncMock(return_value=self.connection)
        monkeypatch.setattr(AsyncConnection, "connect", self.connect)

    def expect_scoped(self, *statements: _Statement, role: str = "viewer") -> None:
        self.pending.extend((_membership(role), _set_tenant(), *statements))

    def _run(
        self, query: str | sql.Composable, params: _Params | list[_Params]
    ) -> tuple[_Row, ...]:
        text = " ".join((query if isinstance(query, str) else query.as_string()).split())
        assert self.pending, f"Unexpected SQL: {text}"
        step = self.pending.popleft()
        if isinstance(step.query, str):
            assert text == step.query
        else:
            for fragment in step.query:
                assert fragment in text
        assert params == step.params
        if step.error is not None:
            raise step.error
        return tuple(row.copy() for row in step.rows)

    def _execute(self, query: str | sql.Composable, params: _Params) -> MagicMock:
        rows = self._run(query, params)
        result = MagicMock(spec=AsyncCursor)
        result.fetchone.return_value = rows[0] if rows else None
        result.fetchall.return_value = list(rows)
        return result

    def _executemany(self, query: str | sql.Composable, params: list[_Params]) -> None:
        self._run(query, params)


@pytest.fixture(autouse=True)
def pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Postgres]:
    postgres = _Postgres(monkeypatch)
    yield postgres
    assert not postgres.pending, f"Unexecuted SQL: {list(postgres.pending)}"


@pytest.fixture(autouse=True)
def boto_client(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock(side_effect=AssertionError("Unexpected DynamoDB client creation"))
    monkeypatch.setattr("herbie.main.boto3.client", client)
    return client


@pytest.fixture
def settings(signed_tokens: SignedTokens) -> Settings:
    return Settings(
        _env_file=None,
        database_url=SecretStr(DSN),
        oidc_issuer=signed_tokens.issuer,
        oidc_audience=signed_tokens.audience,
        oidc_public_key=signed_tokens.public_key,
        dynamodb_endpoint="http://dynamo.invalid:8000",
        dynamodb_region="us-west-2",
        dynamodb_telemetry_table="test-telemetry",
    )


@pytest.fixture
def auth_headers(signed_tokens: SignedTokens) -> dict[str, str]:
    return {"Authorization": f"Bearer {signed_tokens.issue()}"}


@pytest.fixture
def telemetry() -> Mock:
    return Mock(spec_set=TelemetryRepository)


@pytest.fixture
def client(settings: Settings, telemetry: Mock) -> Iterator[TestClient]:
    app = create_app(settings, telemetry_repository=cast(TelemetryRepository, telemetry))
    with TestClient(app) as http:
        yield http


def _page(
    resource: str, *records: FleetRecord, after: UUID | None = None, count: int = 26
) -> _Statement:
    projection, order = "*", "id"
    if resource == "tariffs":
        projection, order = "DISTINCT ON (id) *", "id, version DESC"
    rows = tuple(
        {"tenant_id": TENANT_ID, **record.model_dump(exclude={"connectors"})} for record in records
    )
    return _Statement(
        f'SELECT {projection} FROM "control"."{resource}" '
        "WHERE tenant_id = %s AND (%s::uuid IS NULL OR id > %s) "
        f"ORDER BY {order} LIMIT %s",
        (TENANT_ID, after, after, count),
        rows,
    )


def _anchor(resource: str, offset: UUID, *, exists: bool = True) -> _Statement:
    return _Statement(
        f'SELECT 1 FROM "control"."{resource}" WHERE tenant_id = %s AND id = %s LIMIT 1',
        (TENANT_ID, offset),
        ({"?column?": 1},) if exists else (),
    )


def _connectors(*chargers: Charger) -> _Statement:
    return _Statement(
        "SELECT charger_id, connector_id AS id, power_limit_w FROM control.connectors "
        "WHERE tenant_id = %s AND charger_id = ANY(%s) ORDER BY connector_id",
        (TENANT_ID, [charger.id for charger in chargers]),
        tuple(
            {"charger_id": charger.id, **connector.model_dump()}
            for charger in chargers
            for connector in charger.connectors
        ),
    )


def _charger_lookup(charger: Charger, *, exists: bool = True) -> _Statement:
    return _Statement(
        "SELECT id, site_id, name, power_limit_w FROM control.chargers "
        "WHERE tenant_id = %s AND id = %s",
        (TENANT_ID, charger.id),
        (charger.model_dump(exclude={"connectors"}),) if exists else (),
    )


def _audit(resource: str, record: FleetRecord) -> _Statement:
    return _Statement(
        "INSERT INTO control.fleet_audit (tenant_id, principal_id, resource, resource_id) "
        "VALUES (%s, %s, %s, %s)",
        (TENANT_ID, PRINCIPAL_ID, resource, record.id),
    )


def _reading(
    sequence: int,
    *,
    charger_id: UUID = CHARGER.id,
    connector_id: int = 1,
    tenant_id: UUID = TENANT_ID,
) -> StoredTelemetry:
    payload = TelemetryPayload(cumulative_energy_wh=500, power_w=300, status=ChargerStatus.CHARGING)
    event = TelemetryEvent(
        schema_version="1.0",
        message_id=UUID(int=sequence),
        message_type=MessageType.TELEMETRY_REPORTED,
        occurred_at=NOW,
        sent_at=NOW,
        boot_id=UUID(int=99),
        boot_started_at=NOW,
        sequence=sequence,
        tenant_id=tenant_id,
        charger_id=charger_id,
        connector_id=connector_id,
        payload=payload,
    )
    return StoredTelemetry(event, "test-topic", NOW, "test-only")


@pytest.mark.parametrize("authorization", [None, "Basic dGVzdA==", "Bearer not-a-jwt"])
def test_requires_valid_bearer_token(
    client: TestClient, pg: _Postgres, telemetry: Mock, authorization: str | None
) -> None:
    headers = None if authorization is None else {"Authorization": authorization}
    response = client.get(LATEST, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid bearer token"}
    assert response.headers["WWW-Authenticate"] == "Bearer"
    pg.connect.assert_not_awaited()
    assert not telemetry.mock_calls


@pytest.mark.parametrize(
    "missing", ["database_url", "oidc_issuer", "oidc_audience", "oidc_public_key"]
)
def test_app_without_tenant_configuration_fails_closed(
    settings: Settings, pg: _Postgres, boto_client: Mock, auth_headers: dict[str, str], missing: str
) -> None:
    app = create_app(settings.model_copy(update={missing: None}))
    with TestClient(app) as http:
        response = http.get(LATEST, headers=auth_headers)

    assert response.status_code == 503
    assert response.json() == {"detail": "Tenant API not configured"}
    pg.connect.assert_not_awaited()
    boto_client.assert_not_called()


def test_app_rejects_a_database_login_other_than_the_serving_role(
    settings: Settings, pg: _Postgres
) -> None:
    unsafe_dsn = SecretStr(DSN.replace("herbie_api", "herbie_migrator"))
    with pytest.raises(ValueError, match="herbie_api serving login"):
        create_app(settings.model_copy(update={"database_url": unsafe_dsn}))

    pg.connect.assert_not_awaited()


def test_token_claims_do_not_establish_membership(
    client: TestClient, pg: _Postgres, telemetry: Mock, signed_tokens: SignedTokens
) -> None:
    token = signed_tokens.issue(claims={"tenant_id": str(OTHER_TENANT_ID), "access_role": "admin"})
    pg.pending.append(_membership(None, tenant_id=OTHER_TENANT_ID))

    response = client.get(
        f"/api/v1/tenants/{OTHER_TENANT_ID}/chargers/latest",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found"}
    assert not telemetry.mock_calls


@pytest.mark.parametrize(
    ("resource", "body"),
    [
        ("sites", SITE.model_dump(mode="json")),
        ("chargers", CHARGER.model_dump(mode="json")),
        ("tariffs", TARIFF_BODY),
    ],
)
def test_viewer_cannot_write_even_with_admin_token_claim(
    client: TestClient,
    pg: _Postgres,
    signed_tokens: SignedTokens,
    resource: str,
    body: dict[str, object],
) -> None:
    pg.pending.append(_membership("viewer"))
    token = signed_tokens.issue(claims={"access_role": "admin"})

    headers = {"Authorization": f"Bearer {token}"}
    response = client.post(f"{ROOT}/{resource}", headers=headers, json=body)

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant administrator required"}


def test_list_sites_uses_tenant_local_scope_and_keyset_pagination(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(_page("sites", SITE, NEXT_SITE, count=2))

    first = client.get(f"{ROOT}/sites", headers=auth_headers, params={"limit": 1})

    assert first.status_code == 200
    cursor = f"{TENANT_ID}/sites/{SITE.id}"
    assert first.json() == {"items": [SITE.model_dump(mode="json")], "next_cursor": cursor}
    pg.connect.assert_awaited_once_with(DSN, row_factory=dict_row, connect_timeout=5)
    pg.connection.__aexit__.assert_awaited_once_with(None, None, None)
    pg.expect_scoped(_anchor("sites", SITE.id), _page("sites", NEXT_SITE, after=SITE.id, count=2))

    second = client.get(
        f"{ROOT}/sites", headers=auth_headers, params={"limit": 1, "cursor": cursor}
    )

    assert second.status_code == 200
    assert second.json() == {"items": [NEXT_SITE.model_dump(mode="json")], "next_cursor": None}


def test_list_chargers_hydrates_tenant_scoped_connectors(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(_page("chargers", CHARGER, NEXT_CHARGER), _connectors(CHARGER, NEXT_CHARGER))

    response = client.get(f"{ROOT}/chargers", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "items": [CHARGER.model_dump(mode="json"), NEXT_CHARGER.model_dump(mode="json")],
        "next_cursor": None,
    }


def test_list_tariffs_selects_latest_version_per_id(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(_page("tariffs", TARIFF))

    response = client.get(f"{ROOT}/tariffs", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {"items": [TARIFF.model_dump(mode="json")], "next_cursor": None}


def _site_upsert(site: Site) -> _Statement:
    return _Statement(
        ("INSERT INTO control.sites", "ON CONFLICT (tenant_id, id) DO UPDATE"),
        (
            TENANT_ID,
            site.id,
            site.name,
            site.power_limit_w,
            site.maintenance_start,
            site.maintenance_end,
            site.offline_alert_after_s,
        ),
    )


def _site_reservation(site: Site, reserved_w: int) -> _Statement:
    return _Statement(
        ("SUM(GREATEST(a.applied_w, a.target_w))", "WHERE c.tenant_id = %s AND c.site_id = %s"),
        (TENANT_ID, site.id),
        ({"reserved_w": reserved_w},),
    )


def test_admin_saves_and_audits_site(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(
        _site_upsert(SITE), _site_reservation(SITE, 0), _audit("sites", SITE), role="admin"
    )
    body = {**SITE.model_dump(mode="json"), "name": f"  {SITE.name}  "}

    response = client.post(f"{ROOT}/sites", headers=auth_headers, json=body)

    assert response.status_code == 200
    assert response.json() == SITE.model_dump(mode="json")
    pg.connection.__aexit__.assert_awaited_once_with(None, None, None)


_CHARGER_UPSERT = _Statement(
    ("INSERT INTO control.chargers", "ON CONFLICT (tenant_id, id) DO UPDATE"),
    (TENANT_ID, CHARGER.id, CHARGER.site_id, CHARGER.name, CHARGER.power_limit_w),
)


def _lock_charger(charger: Charger, *, exists: bool = True) -> tuple[_Statement, _Statement]:
    return (
        _Statement(
            "SELECT pg_catalog.pg_advisory_xact_lock(1, pg_catalog.hashtext(%s))",
            (f"{TENANT_ID}:{charger.id}",),
        ),
        _Statement(
            "SELECT site_id FROM control.chargers WHERE tenant_id = %s AND id = %s",
            (TENANT_ID, charger.id),
            ({"site_id": charger.site_id},) if exists else (),
        ),
    )


def _lock_site(site: Site, *, exists: bool = True) -> _Statement:
    return _Statement(
        "SELECT power_limit_w FROM control.sites "
        "WHERE tenant_id = %s AND id = %s FOR NO KEY UPDATE",
        (TENANT_ID, site.id),
        ({"power_limit_w": site.power_limit_w},) if exists else (),
    )


def test_admin_saves_charger_and_returns_persisted_connectors(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    submitted = [CHARGER.connectors[-1], CHARGER.connectors[0]]
    pg.expect_scoped(
        *_lock_charger(CHARGER, exists=False),
        _lock_site(SITE),
        _CHARGER_UPSERT,
        _Statement(
            ("INSERT INTO control.connectors", "ON CONFLICT (tenant_id, charger_id, connector_id)"),
            [(TENANT_ID, CHARGER.id, item.id, item.power_limit_w) for item in submitted],
        ),
        _audit("chargers", CHARGER),
        _connectors(CHARGER),
        role="admin",
    )
    body = {**CHARGER.model_dump(mode="json"), "connectors": [c.model_dump() for c in submitted]}

    response = client.post(f"{ROOT}/chargers", headers=auth_headers, json=body)

    assert response.status_code == 200
    assert response.json() == CHARGER.model_dump(mode="json")
    pg.cursor.executemany.assert_awaited_once()


def _append_tariff(tariff: Tariff) -> tuple[_Statement, _Statement]:
    return (
        _Statement(
            (
                "INSERT INTO control.tariffs",
                "COALESCE(MAX(version), 0) + 1",
                "FROM control.tariffs WHERE tenant_id = %s AND id = %s RETURNING version",
            ),
            (
                TENANT_ID,
                tariff.id,
                tariff.name,
                tariff.currency,
                tariff.energy_minor_per_kwh,
                tariff.session_fee_minor,
                TENANT_ID,
                tariff.id,
            ),
            ({"version": tariff.version},),
        ),
        _audit("tariffs", tariff),
    )


def test_admin_appends_and_audits_tariff_version(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(*_append_tariff(TARIFF), role="admin")

    response = client.post(f"{ROOT}/tariffs", headers=auth_headers, json=TARIFF_BODY)

    assert response.status_code == 201
    assert response.json() == TARIFF.model_dump(mode="json")


@pytest.mark.parametrize(
    ("resource", "body"),
    [
        ("sites", {**SITE.model_dump(mode="json"), "tenant_id": str(OTHER_TENANT_ID)}),
        ("sites", {**SITE.model_dump(mode="json"), "maintenance_end": None}),
        ("sites", {**SITE.model_dump(mode="json"), "maintenance_end": NOW.isoformat()}),
        (
            "chargers",
            {
                **CHARGER.model_dump(mode="json"),
                "connectors": [CHARGER.connectors[0].model_dump()] * 2,
            },
        ),
    ],
    ids=["extra-tenant", "missing-maintenance-end", "non-increasing-window", "duplicate-connector"],
)
def test_invalid_fleet_models_are_rejected_before_postgres(
    client: TestClient,
    pg: _Postgres,
    auth_headers: dict[str, str],
    resource: str,
    body: dict[str, object],
) -> None:
    response = client.post(f"{ROOT}/{resource}", headers=auth_headers, json=body)

    assert response.status_code == 422
    pg.connect.assert_not_awaited()


@pytest.mark.parametrize(
    "cursor",
    [
        "not-a-cursor",
        f"{OTHER_TENANT_ID}/sites/{SITE.id}",
        f"{TENANT_ID}/chargers/{SITE.id}",
        f"{TENANT_ID}/sites/not-a-uuid",
    ],
    ids=["malformed", "other-tenant", "wrong-resource", "invalid-uuid"],
)
def test_invalid_cursor_is_rejected_without_selecting_fleet_data(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], cursor: str
) -> None:
    pg.expect_scoped()

    response = client.get(f"{ROOT}/sites", headers=auth_headers, params={"cursor": cursor})

    assert response.status_code == 400
    assert response.json() == {"detail": "Cursor not valid in this fleet"}


def test_cursor_anchor_must_exist_in_the_authorized_tenant(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    absent = UUID(int=999)
    pg.expect_scoped(_anchor("sites", absent, exists=False))

    response = client.get(
        f"{ROOT}/sites", headers=auth_headers, params={"cursor": f"{TENANT_ID}/sites/{absent}"}
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "Cursor not valid in this fleet"}


def test_postgres_operational_error_returns_503(
    client: TestClient, pg: _Postgres, telemetry: Mock, auth_headers: dict[str, str]
) -> None:
    pg.connect.side_effect = OperationalError("test database connection failed")

    response = client.get(LATEST, headers=auth_headers)

    assert response.status_code == 503
    assert response.json() == {"detail": "Fleet database unavailable"}
    assert not telemetry.mock_calls


def test_integrity_error_exits_transaction_without_success_audit(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    conflict = ForeignKeyViolation("site does not exist in tenant")
    pg.expect_scoped(
        *_lock_charger(CHARGER, exists=False),
        _lock_site(SITE),
        replace(_CHARGER_UPSERT, error=conflict),
        role="admin",
    )

    response = client.post(
        f"{ROOT}/chargers", headers=auth_headers, json=CHARGER.model_dump(mode="json")
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "Fleet record conflicts with tenant configuration"}
    pg.connection.__aexit__.assert_awaited_once_with(ForeignKeyViolation, conflict, ANY)


def test_latest_only_returns_telemetry_for_the_current_inventory_page(
    client: TestClient, pg: _Postgres, telemetry: Mock, auth_headers: dict[str, str]
) -> None:
    following = _reading(100, charger_id=NEXT_CHARGER.id, connector_id=5)
    readings = [
        _reading(101, tenant_id=OTHER_TENANT_ID),
        _reading(102, connector_id=5),
        following,
    ]

    async def fetch(tenant_id: UUID) -> list[StoredTelemetry]:
        assert tenant_id == TENANT_ID
        assert pg.connection.__aexit__.await_count == telemetry.list_latest_for_tenant.await_count
        return readings

    telemetry.list_latest_for_tenant.side_effect = fetch
    pg.expect_scoped(
        _page("chargers", CHARGER, NEXT_CHARGER, count=2), _connectors(CHARGER, NEXT_CHARGER)
    )

    first = client.get(LATEST, headers=auth_headers, params={"limit": 1})

    assert first.status_code == 200
    cursor = f"{TENANT_ID}/latest/{CHARGER.id}"
    assert first.json() == {"items": [], "next_cursor": cursor}
    pg.expect_scoped(
        _anchor("chargers", CHARGER.id),
        _page("chargers", NEXT_CHARGER, after=CHARGER.id, count=2),
        _connectors(NEXT_CHARGER),
    )

    second = client.get(LATEST, headers=auth_headers, params={"limit": 1, "cursor": cursor})

    assert second.status_code == 200
    assert second.json() == {
        "items": [following.event.model_dump(mode="json")],
        "next_cursor": None,
    }
    assert telemetry.list_latest_for_tenant.await_args_list == [call(TENANT_ID), call(TENANT_ID)]
    telemetry.latest_for_connector.assert_not_awaited()


def test_charger_latest_only_queries_authorized_connectors_and_filters_readings(
    client: TestClient, pg: _Postgres, telemetry: Mock, auth_headers: dict[str, str]
) -> None:
    visible = _reading(100)
    results: dict[int, StoredTelemetry | None] = {
        1: visible,
        2: _reading(101, connector_id=2, tenant_id=OTHER_TENANT_ID),
        3: _reading(102, connector_id=3, charger_id=NEXT_CHARGER.id),
        4: None,
    }

    async def fetch(tenant_id: UUID, charger_id: UUID, connector_id: int) -> StoredTelemetry | None:
        pg.connection.__aexit__.assert_awaited_once_with(None, None, None)
        assert (tenant_id, charger_id) == (TENANT_ID, CHARGER.id)
        return results[connector_id]

    telemetry.latest_for_connector.side_effect = fetch
    pg.expect_scoped(_charger_lookup(CHARGER), _connectors(CHARGER))

    response = client.get(f"{ROOT}/chargers/{CHARGER.id}/latest", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "items": [visible.event.model_dump(mode="json")],
        "next_cursor": None,
    }
    assert telemetry.latest_for_connector.await_args_list == [
        call(TENANT_ID, CHARGER.id, connector.id) for connector in CHARGER.connectors
    ]
    telemetry.list_latest_for_tenant.assert_not_awaited()


def test_empty_fleet_and_unknown_charger_skip_telemetry(
    client: TestClient, pg: _Postgres, telemetry: Mock, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(_page("chargers"))
    pg.expect_scoped(_charger_lookup(CHARGER, exists=False))

    empty = client.get(LATEST, headers=auth_headers)
    missing = client.get(f"{ROOT}/chargers/{CHARGER.id}/latest", headers=auth_headers)

    assert empty.status_code == 200
    assert empty.json() == {"items": [], "next_cursor": None}
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Charger not found"}
    assert not telemetry.mock_calls


@pytest.mark.parametrize("single_charger", [False, True], ids=["fleet", "charger"])
def test_telemetry_errors_are_mapped_to_503(
    client: TestClient,
    pg: _Postgres,
    telemetry: Mock,
    auth_headers: dict[str, str],
    single_charger: bool,
) -> None:
    if single_charger:
        pg.expect_scoped(_charger_lookup(NEXT_CHARGER), _connectors(NEXT_CHARGER))
        telemetry.latest_for_connector.side_effect = ClientError(
            {"Error": {"Code": "InternalServerError", "Message": "test service failure"}}, "GetItem"
        )
        path = f"{ROOT}/chargers/{NEXT_CHARGER.id}/latest"
    else:
        pg.expect_scoped(_page("chargers", NEXT_CHARGER), _connectors(NEXT_CHARGER))
        telemetry.list_latest_for_tenant.side_effect = EndpointConnectionError(
            endpoint_url="http://dynamo.invalid:8000"
        )
        path = LATEST

    response = client.get(path, headers=auth_headers)

    assert response.status_code == 503
    assert response.json() == {"detail": "Telemetry database unavailable"}


def test_app_builds_default_telemetry_repository_lazily_and_reuses_it(
    settings: Settings,
    pg: _Postgres,
    boto_client: Mock,
    telemetry: Mock,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dynamodb = object()
    boto_client.side_effect = None
    boto_client.return_value = dynamodb
    repository_factory = Mock(return_value=telemetry)
    monkeypatch.setattr("herbie.main.DynamoTelemetryRepository", repository_factory)
    telemetry.list_latest_for_tenant.return_value = []
    telemetry.latest_for_connector.return_value = None

    with TestClient(create_app(settings)) as http:
        pg.connect.assert_not_awaited()
        pg.expect_scoped(_page("chargers"))
        assert http.get(LATEST, headers=auth_headers).status_code == 200
        boto_client.assert_not_called()
        repository_factory.assert_not_called()

        pg.expect_scoped(_page("chargers", NEXT_CHARGER), _connectors(NEXT_CHARGER))
        pg.expect_scoped(_charger_lookup(NEXT_CHARGER), _connectors(NEXT_CHARGER))
        charger_latest = f"{ROOT}/chargers/{NEXT_CHARGER.id}/latest"
        assert http.get(LATEST, headers=auth_headers).status_code == 200
        assert http.get(charger_latest, headers=auth_headers).status_code == 200

    boto_client.assert_called_once_with(
        "dynamodb", endpoint_url=settings.dynamodb_endpoint, region_name=settings.dynamodb_region
    )
    repository_factory.assert_called_once_with(dynamodb, settings.dynamodb_telemetry_table)
    telemetry.list_latest_for_tenant.assert_awaited_once_with(TENANT_ID)
    telemetry.latest_for_connector.assert_awaited_once_with(TENANT_ID, NEXT_CHARGER.id, 5)


SESSION = Session(
    id=UUID(int=40),
    site_id=SITE.id,
    charger_id=CHARGER.id,
    connector_id=1,
    state="active",
    weight=2,
    started_at=NOW,
    stopped_at=None,
)
STOPPED = SESSION.model_copy(update={"state": "stopped", "stopped_at": NOW + timedelta(minutes=1)})
SESSIONS = f"{ROOT}/sessions"
STOP = f"{SESSIONS}/{SESSION.id}/stop"
ALLOCATIONS = f"{ROOT}/allocations"
SESSION_BODY = {"charger_id": str(CHARGER.id), "connector_id": 1, "weight": 2}
START_HASH = sha256(f"start:{CHARGER.id}:1:2".encode("ascii")).digest()
STOP_HASH = sha256(f"stop:{SESSION.id}".encode("ascii")).digest()
COMMAND = PowerCommand(
    id=UUID(int=50),
    tenant_id=TENANT_ID,
    charger_id=CHARGER.id,
    connector_id=1,
    target_w=15_000,
    version=1,
    issued_at=NOW,
    expires_at=NOW + timedelta(minutes=5),
)
ACK = CommandAck(command_id=COMMAND.id, connector_id=1, version=1, applied_w=15_000)


def _idempotency(
    key: str, digest: bytes, session: Session | None = None
) -> tuple[_Statement, _Statement]:
    rows: tuple[_Row, ...] = ()
    if session is not None:
        rows = ({"request_hash": digest, "response": session.model_dump(mode="json")},)
    return (
        _Statement(
            "SELECT pg_catalog.pg_advisory_xact_lock(2, pg_catalog.hashtext(%s))",
            (f"{TENANT_ID}:{PRINCIPAL_ID}:{key}",),
        ),
        _Statement(
            ("SELECT request_hash, response FROM control.session_idempotency", "principal_id = %s"),
            (TENANT_ID, PRINCIPAL_ID, key),
            rows,
        ),
    )


def _snapshot(key: str, digest: bytes) -> _Statement:
    return _Statement(
        ("INSERT INTO control.session_idempotency", "request_hash, response"),
        (TENANT_ID, PRINCIPAL_ID, key, digest, ANY),
    )


def _recompute(**power: int) -> _Statement:
    row: _Row = {
        "charger_id": CHARGER.id,
        "connector_id": 1,
        "connector_limit_w": 15_000,
        "charger_limit_w": CHARGER.power_limit_w,
        "weight": 0,
        "target_w": 0,
        "applied_w": 0,
        "version": 0,
        "applied_version": 0,
        **power,
    }
    return _Statement(
        ("LEFT JOIN control.sessions", "WHERE c.tenant_id = %s AND ch.site_id = %s"),
        (TENANT_ID, SITE.id),
        (row,),
    )


def _commands(
    target: int,
    version: int,
    command_id: object = ANY,
    *,
    applied_w: int = 0,
    applied_version: int = 0,
) -> tuple[_Statement, _Statement]:
    return (
        _Statement(
            ("INSERT INTO control.allocations", "SET target_w = EXCLUDED.target_w"),
            [(TENANT_ID, CHARGER.id, 1, target, applied_w, version, applied_version)],
        ),
        _Statement(
            ("INSERT INTO control.power_commands", "statement_timestamp() + interval '5 minutes'"),
            [(TENANT_ID, command_id, CHARGER.id, 1, target, version)],
        ),
    )


_SESSION_LOOKUP = _Statement(
    "SELECT site_id FROM control.sessions WHERE tenant_id = %s AND id = %s",
    (TENANT_ID, SESSION.id),
    ({"site_id": SITE.id},),
)
_LOCK_ACTIVE_SESSION = _Statement(
    "SELECT id FROM control.sessions WHERE tenant_id = %s AND id = %s "
    "AND state = 'active' FOR NO KEY UPDATE",
    (TENANT_ID, SESSION.id),
    ({"id": SESSION.id},),
)
_LOCK_USAGE_SHARED = _Statement(
    "SELECT pg_catalog.pg_advisory_xact_lock_shared(3, pg_catalog.hashtext(%s))", (str(TENANT_ID),)
)
_UNOCCUPIED = _Statement(
    ("AS occupied", "s.state = 'active'"), (TENANT_ID, CHARGER.id, 1), ({"occupied": False},)
)
_STOP_ACTIVE = _Statement(
    ("UPDATE control.sessions SET state = 'stopped'", "AND state = 'active'"),
    (TENANT_ID, SESSION.id),
    (STOPPED.model_dump(),),
)
_START_EVENT = _Statement(
    ("INSERT INTO control.session_events",), (TENANT_ID, SESSION.id, "started", NOW)
)
_STOP_EVENT = _Statement(
    ("INSERT INTO control.session_events",), (TENANT_ID, SESSION.id, "stopped", STOPPED.stopped_at)
)


def test_stop_releases_acknowledged_power_with_the_next_command_version(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(
        *_idempotency("stop", STOP_HASH),
        _SESSION_LOOKUP,
        _lock_site(SITE),
        _LOCK_ACTIVE_SESSION,
        _LOCK_USAGE_SHARED,
        _STOP_ACTIVE,
        _STOP_EVENT,
        _recompute(target_w=15_000, applied_w=15_000, version=1, applied_version=1),
        *_commands(0, 2, applied_w=15_000, applied_version=1),
        _snapshot("stop", STOP_HASH),
        role="admin",
    )

    response = client.post(
        f"{SESSIONS}/{SESSION.id}/stop", headers=auth_headers | {"Idempotency-Key": "stop"}
    )

    assert response.status_code == 200
    assert response.json() == STOPPED.model_dump(mode="json")


def _insert_session(session: Session) -> _Statement:
    return _Statement(
        (
            "INSERT INTO control.sessions",
            "FROM control.tariffs WHERE tenant_id = %s AND id = choice.tariff_id",
            "ORDER BY version DESC LIMIT 1",
            "WHERE choice.tariff_id IS NULL OR t.id IS NOT NULL",
            "RETURNING id, site_id",
        ),
        (TENANT_ID, session.id, SITE.id, CHARGER.id, 1, 2, session.tariff_id, TENANT_ID),
        (session.model_dump(),),
    )


def test_start_stop_and_replay_each_original_response(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    start_headers = auth_headers | {"Idempotency-Key": "start"}
    stop_headers = auth_headers | {"Idempotency-Key": "stop"}
    monkeypatch.setattr("herbie.domain.sessions.uuid4", Mock(side_effect=[SESSION.id, COMMAND.id]))
    pg.expect_scoped(
        *_idempotency("start", START_HASH),
        *_lock_charger(CHARGER),
        _lock_site(SITE),
        _UNOCCUPIED,
        _LOCK_USAGE_SHARED,
        _insert_session(SESSION),
        _START_EVENT,
        _recompute(weight=2),
        *_commands(15_000, 1, COMMAND.id),
        _snapshot("start", START_HASH),
        role="admin",
    )
    created = client.post(SESSIONS, headers=start_headers, json=SESSION_BODY)
    assert created.status_code == 201
    snapshot = pg.connection.execute.await_args.args[1][-1]
    assert isinstance(snapshot, Jsonb)
    assert snapshot.obj == created.json() == SESSION.model_dump(mode="json")

    pg.expect_scoped(
        *_idempotency("stop", STOP_HASH),
        _SESSION_LOOKUP,
        _lock_site(SITE),
        _LOCK_ACTIVE_SESSION,
        _LOCK_USAGE_SHARED,
        _STOP_ACTIVE,
        _STOP_EVENT,
        _recompute(target_w=15_000, version=1),
        _snapshot("stop", STOP_HASH),
        role="admin",
    )
    stopped = client.post(STOP, headers=stop_headers)
    assert stopped.status_code == 200
    assert stopped.json() == STOPPED.model_dump(mode="json")

    pg.expect_scoped(*_idempotency("start", START_HASH, SESSION), role="admin")
    assert client.post(SESSIONS, headers=start_headers, json=SESSION_BODY).json() == created.json()
    pg.expect_scoped(*_idempotency("stop", STOP_HASH, STOPPED), role="admin")
    assert client.post(STOP, headers=stop_headers).json() == stopped.json()
    pg.expect_scoped(*_idempotency("start", START_HASH, SESSION), role="admin")
    assert client.post(STOP, headers=start_headers).status_code == 409
    pg.expect_scoped(*_idempotency("start", START_HASH, SESSION), role="admin")
    different_weight = client.post(
        SESSIONS, headers=start_headers, json=SESSION_BODY | {"weight": 3}
    )
    assert different_weight.status_code == 409


@pytest.mark.parametrize("case", ["missing-charger", "missing-connector", "occupied"])
def test_start_rejects_unavailable_connector(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], case: str
) -> None:
    steps = [
        *_idempotency("start", START_HASH),
        *_lock_charger(CHARGER, exists=case != "missing-charger"),
    ]
    if case != "missing-charger":
        steps += [
            _lock_site(SITE),
            _Statement(
                ("a.applied_w <> 0 OR a.version <> a.applied_version",),
                (TENANT_ID, CHARGER.id, 1),
                ({"occupied": True},) if case == "occupied" else (),
            ),
        ]
    pg.expect_scoped(*steps, role="admin")
    headers = auth_headers | {"Idempotency-Key": "start"}
    response = client.post(SESSIONS, headers=headers, json=SESSION_BODY)
    assert response.status_code == (409 if case == "occupied" else 404)


@pytest.mark.parametrize("exists", [False, True], ids=["missing", "already-stopped"])
def test_stop_requires_active_session_for_a_new_key(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], exists: bool
) -> None:
    steps = (
        [_SESSION_LOOKUP, _lock_site(SITE), replace(_LOCK_ACTIVE_SESSION, rows=())]
        if exists
        else [replace(_SESSION_LOOKUP, rows=())]
    )
    pg.expect_scoped(*_idempotency("stop", STOP_HASH), *steps, role="admin")
    response = client.post(STOP, headers=auth_headers | {"Idempotency-Key": "stop"})
    assert response.status_code == (409 if exists else 404)


def test_session_writes_require_key_and_admin_and_validate_strict_body(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    headers = auth_headers | {"Idempotency-Key": "start"}
    assert client.post(SESSIONS, headers=auth_headers, json=SESSION_BODY).status_code == 422
    assert client.post(STOP, headers=auth_headers).status_code == 422
    invalid = SESSION_BODY | {"weight": "2"}
    assert client.post(SESSIONS, headers=headers, json=invalid).status_code == 422
    pg.connect.assert_not_awaited()
    pg.pending.append(_membership())
    assert client.post(SESSIONS, headers=headers, json=SESSION_BODY).status_code == 403
    pg.pending.append(_membership())
    assert client.post(STOP, headers=headers).status_code == 403


def test_viewer_lists_sessions_with_tenant_scoped_uuid_pages(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    following = STOPPED.model_copy(update={"id": UUID(int=41)})
    query = ("FROM control.sessions", "WHERE tenant_id = %s", "ORDER BY id LIMIT %s")
    pg.expect_scoped(
        _Statement(
            query, (TENANT_ID, None, None, 2), (SESSION.model_dump(), following.model_dump())
        )
    )
    first = client.get(SESSIONS, headers=auth_headers, params={"limit": 1})
    cursor = f"{TENANT_ID}/sessions/{SESSION.id}"
    assert first.json() == {"items": [SESSION.model_dump(mode="json")], "next_cursor": cursor}

    anchor = _Statement(("SELECT 1 FROM control.sessions",), (TENANT_ID, SESSION.id), ({"ok": 1},))
    pg.expect_scoped(
        anchor, _Statement(query, (TENANT_ID, SESSION.id, SESSION.id, 2), (following.model_dump(),))
    )
    second = client.get(SESSIONS, headers=auth_headers, params={"limit": 1, "cursor": cursor})
    assert second.json() == {"items": [following.model_dump(mode="json")], "next_cursor": None}
    pg.expect_scoped(replace(anchor, rows=()))
    assert client.get(SESSIONS, headers=auth_headers, params={"cursor": cursor}).status_code == 400


def test_viewer_lists_allocations_with_stable_connector_pages(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pending = Allocation(
        site_id=SITE.id,
        charger_id=CHARGER.id,
        connector_id=1,
        target_w=15_000,
        applied_w=0,
        version=1,
        applied_version=0,
    )
    unused = pending.model_copy(update={"connector_id": 2, "target_w": 0, "version": 0})
    query = ("LEFT JOIN control.allocations", "ORDER BY c.charger_id, c.connector_id LIMIT %s")
    pg.expect_scoped(
        _Statement(
            query, (TENANT_ID, None, None, None, 2), (pending.model_dump(), unused.model_dump())
        )
    )
    first = client.get(ALLOCATIONS, headers=auth_headers, params={"limit": 1})
    cursor = f"{TENANT_ID}/allocations/{CHARGER.id}:1"
    assert first.json() == {"items": [pending.model_dump(mode="json")], "next_cursor": cursor}

    anchor = _Statement(
        ("SELECT 1 FROM control.connectors",), (TENANT_ID, CHARGER.id, 1), ({"ok": 1},)
    )
    pg.expect_scoped(
        anchor, _Statement(query, (TENANT_ID, CHARGER.id, CHARGER.id, 1, 2), (unused.model_dump(),))
    )
    second = client.get(ALLOCATIONS, headers=auth_headers, params={"limit": 1, "cursor": cursor})
    assert second.json() == {"items": [unused.model_dump(mode="json")], "next_cursor": None}
    pg.expect_scoped(replace(anchor, rows=()))
    assert (
        client.get(ALLOCATIONS, headers=auth_headers, params={"cursor": cursor}).status_code == 400
    )
    pg.expect_scoped()
    invalid = client.get(ALLOCATIONS, headers=auth_headers, params={"cursor": cursor[:-1] + "0"})
    assert invalid.status_code == 400


def test_site_cap_cannot_drop_below_reservation(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    site = SITE.model_copy(update={"power_limit_w": 8_000})
    pg.expect_scoped(_site_upsert(site), _site_reservation(site, 9_000), role="admin")
    response = client.post(f"{ROOT}/sites", headers=auth_headers, json=site.model_dump(mode="json"))
    assert response.status_code == 409
    pg.connection.__aexit__.assert_awaited_once_with(FleetConflictError, ANY, ANY)


def _charger_reservation(reserved_w: int, *, outstanding: bool = False) -> _Statement:
    return _Statement(
        ("GREATEST(applied_w, target_w) AS reserved_w", "FROM control.allocations"),
        (TENANT_ID, CHARGER.id),
        ({"connector_id": 1, "reserved_w": reserved_w, "outstanding": outstanding},),
    )


_ACTIVE_CHARGER = _Statement(
    "SELECT 1 FROM control.sessions "
    "WHERE tenant_id = %s AND charger_id = %s AND state = 'active' LIMIT 1",
    (TENANT_ID, CHARGER.id),
    ({"ok": 1},),
)


@pytest.mark.parametrize(
    "change", ["charger-cap", "connector-cap", "in-flight", "active", "missing-site"]
)
def test_charger_configuration_preserves_reservations_and_occupancy(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], change: str
) -> None:
    body = CHARGER.model_dump(mode="json")
    steps = [*_lock_charger(CHARGER), _lock_site(SITE)]
    if change == "charger-cap":
        body["power_limit_w"] = 4_000
    elif change == "connector-cap":
        body["connectors"] = [{"id": 1, "power_limit_w": 4_000}]
    else:
        body["site_id"] = str(NEXT_SITE.id)
        steps.append(_lock_site(NEXT_SITE, exists=change != "missing-site"))
    if change != "missing-site":
        steps.append(
            _charger_reservation(
                5_000 if change.endswith("-cap") else 0, outstanding=change == "in-flight"
            )
        )
    if change == "active":
        steps.append(_ACTIVE_CHARGER)
    pg.expect_scoped(*steps, role="admin")
    assert client.post(f"{ROOT}/chargers", headers=auth_headers, json=body).status_code == 409


def test_idle_charger_move_locks_both_sites_in_uuid_order(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    previous = CHARGER.model_copy(update={"site_id": NEXT_SITE.id})
    pg.expect_scoped(
        *_lock_charger(previous),
        _lock_site(SITE),
        _lock_site(NEXT_SITE),
        _charger_reservation(0),
        replace(_ACTIVE_CHARGER, rows=()),
        _CHARGER_UPSERT,
        _Statement(
            ("INSERT INTO control.connectors", "ON CONFLICT (tenant_id, charger_id, connector_id)"),
            [(TENANT_ID, CHARGER.id, item.id, item.power_limit_w) for item in CHARGER.connectors],
        ),
        _audit("chargers", CHARGER),
        _connectors(CHARGER),
        role="admin",
    )
    body = CHARGER.model_dump(mode="json")
    response = client.post(f"{ROOT}/chargers", headers=auth_headers, json=body)
    assert response.status_code == 200
    assert response.json() == body


@pytest.mark.asyncio
async def test_worker_outbox_uses_local_scope_and_only_marks_publication(pg: _Postgres) -> None:
    pg.pending.extend(
        (
            _set_tenant(),
            _Statement(
                (
                    "p.published_at IS NULL AND p.acknowledged_at IS NULL",
                    "p.expires_at > statement_timestamp()",
                    "ORDER BY (p.target_w >= a.applied_w)",
                ),
                (TENANT_ID, 50),
                (COMMAND.model_dump(),),
            ),
            _Statement(
                ("SET published_at = statement_timestamp()", "WHERE tenant_id = %s AND id = %s"),
                (TENANT_ID, COMMAND.id),
            ),
        )
    )
    async with PostgresFleet(DSN).service_transaction(TENANT_ID) as tx:
        assert tx.principal_id is None
        outbox = SessionStore(tx)
        assert await outbox.pending_commands() == [COMMAND]
        await outbox.mark_published(COMMAND.id)
        with pytest.raises(AdminRequiredError):
            await outbox.start(StartSession.model_validate(SESSION_BODY), "not-an-operator")
    pg.connection.set_isolation_level.assert_awaited_once_with(IsolationLevel.READ_COMMITTED)
    pg.connection.__aexit__.assert_awaited_once_with(None, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state", ["unknown", "mismatched", "stale", "expired", "duplicate", "applied"]
)
async def test_ack_is_scoped_current_unexpired_and_duplicate_safe(
    pg: _Postgres, state: str
) -> None:
    steps = [_set_tenant(), *_lock_charger(CHARGER, exists=state != "unknown")]
    ack = ACK.model_copy(update={"applied_w": 7_000}) if state == "mismatched" else ACK
    if state != "unknown":
        row: _Row = {
            "acknowledged_at": NOW if state == "duplicate" else None,
            "is_current": state not in ("stale", "duplicate"),
        }
        steps += [
            _lock_site(SITE),
            _Statement(
                (
                    "FROM control.power_commands AS p",
                    "WHERE p.tenant_id = %s AND p.charger_id = %s AND p.connector_id = %s",
                    "p.id = %s AND p.version = %s AND p.target_w = %s",
                    "FOR NO KEY UPDATE OF p",
                ),
                (TENANT_ID, CHARGER.id, 1, COMMAND.id, 1, ack.applied_w),
                () if state == "mismatched" else (row,),
            ),
        ]
    if state in ("expired", "applied"):
        steps.append(
            _Statement(
                (
                    "SET acknowledged_at = statement_timestamp()",
                    "expires_at > statement_timestamp()",
                ),
                (TENANT_ID, COMMAND.id),
                ({"id": COMMAND.id},) if state == "applied" else (),
            )
        )
    if state == "applied":
        steps += [
            _Statement(
                ("UPDATE control.allocations SET applied_w",), (15_000, 1, TENANT_ID, CHARGER.id, 1)
            ),
            _recompute(applied_w=15_000, target_w=15_000, version=1, applied_version=1),
            *_commands(0, 2, applied_w=15_000, applied_version=1),
        ]
    pg.pending.extend(steps)
    async with PostgresFleet(DSN).service_transaction(TENANT_ID) as tx:
        accepted = await SessionStore(tx).acknowledge(CHARGER.id, ack)
        assert accepted == (state in ("applied", "duplicate"))


@pytest.mark.parametrize(
    "extra",
    [{"connector_id": True}, {"version": "1"}, {"applied_w": 15_000.0}, {"site_id": SITE.id}],
)
def test_ack_model_rejects_coerced_values_and_unknown_fields(extra: dict[str, object]) -> None:
    assert CommandAck.model_validate_json(ACK.model_dump_json()) == ACK
    with pytest.raises(ValidationError):
        CommandAck.model_validate(ACK.model_dump(mode="json") | extra)


_PRICED = SESSION.model_copy(
    update={
        "tariff_id": TARIFF.id,
        "tariff_version": TARIFF.version,
        "currency": TARIFF.currency,
        "energy_minor_per_kwh": TARIFF.energy_minor_per_kwh,
        "session_fee_minor": TARIFF.session_fee_minor,
    }
)
_BILLABLE = _PRICED.model_copy(update={"state": "stopped", "stopped_at": STOPPED.stopped_at})
_PRICED_BODY = SESSION_BODY | {"tariff_id": str(TARIFF.id)}
_PRICED_HASH = sha256(f"start:{CHARGER.id}:1:2:{TARIFF.id}".encode("ascii")).digest()


def test_start_freezes_tariff_and_idempotency_across_tariff_edit(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = auth_headers | {"Idempotency-Key": "priced"}
    monkeypatch.setattr("herbie.domain.sessions.uuid4", Mock(side_effect=[SESSION.id, COMMAND.id]))
    pg.expect_scoped(
        *_idempotency("priced", _PRICED_HASH),
        *_lock_charger(CHARGER),
        _lock_site(SITE),
        _UNOCCUPIED,
        _LOCK_USAGE_SHARED,
        _insert_session(_PRICED),
        _START_EVENT,
        _recompute(weight=2),
        *_commands(15_000, 1, COMMAND.id),
        _snapshot("priced", _PRICED_HASH),
        role="admin",
    )
    created = client.post(SESSIONS, headers=headers, json=_PRICED_BODY)
    assert created.status_code == 201
    assert created.json() == _PRICED.model_dump(mode="json")

    edited = TARIFF.model_copy(
        update={"version": 4, "currency": "EUR", "energy_minor_per_kwh": 99, "session_fee_minor": 0}
    )
    pg.expect_scoped(*_append_tariff(edited), role="admin")
    updated = client.post(
        f"{ROOT}/tariffs",
        headers=auth_headers,
        json=edited.model_dump(mode="json", exclude={"version"}),
    )
    assert updated.status_code == 201
    pg.expect_scoped(*_idempotency("priced", _PRICED_HASH, _PRICED), role="admin")
    assert client.post(SESSIONS, headers=headers, json=_PRICED_BODY).json() == created.json()
    pg.expect_scoped(*_idempotency("priced", _PRICED_HASH, _PRICED), role="admin")
    different = client.post(
        SESSIONS, headers=headers, json=_PRICED_BODY | {"tariff_id": str(UUID(int=31))}
    )
    assert different.status_code == 409

    pg.expect_scoped(
        *_idempotency("stop", STOP_HASH),
        _SESSION_LOOKUP,
        _lock_site(SITE),
        _LOCK_ACTIVE_SESSION,
        _LOCK_USAGE_SHARED,
        replace(_STOP_ACTIVE, rows=(_BILLABLE.model_dump(),)),
        _STOP_EVENT,
        _recompute(target_w=15_000, version=1),
        _snapshot("stop", STOP_HASH),
        role="admin",
    )
    stopped = client.post(STOP, headers=auth_headers | {"Idempotency-Key": "stop"})
    assert stopped.status_code == 200
    assert stopped.json() == _BILLABLE.model_dump(mode="json")


def test_priced_start_rejects_tariff_absent_from_resolved_tenant(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("herbie.domain.sessions.uuid4", Mock(return_value=SESSION.id))
    pg.expect_scoped(
        *_idempotency("priced", _PRICED_HASH),
        *_lock_charger(CHARGER),
        _lock_site(SITE),
        _UNOCCUPIED,
        _LOCK_USAGE_SHARED,
        replace(_insert_session(_PRICED), rows=()),
        role="admin",
    )
    response = client.post(
        SESSIONS, headers=auth_headers | {"Idempotency-Key": "priced"}, json=_PRICED_BODY
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Tariff not found"}


_BILLING = f"{ROOT}/billing"
_CHARGE_PATH = f"{_BILLING}/charges/{SESSION.id}"
_CHARGE = SessionCharge(
    session_id=SESSION.id,
    tariff_id=TARIFF.id,
    tariff_version=TARIFF.version,
    currency=TARIFF.currency,
    energy_wh=2_500,
    energy_minor_per_kwh=TARIFF.energy_minor_per_kwh,
    energy_minor=88,
    session_fee_minor=TARIFF.session_fee_minor,
    total_minor=138,
    charged_at=NOW + timedelta(minutes=2),
)
_CHARGE_LOOKUP = _Statement(
    "SELECT * FROM control.session_charges WHERE tenant_id = %s AND session_id = %s",
    (TENANT_ID, SESSION.id),
)
_CHECKPOINT = _Statement(
    (
        "FROM control.session_meter_decisions WHERE tenant_id = %s AND session_id = %s",
        "AND decision IN ('baseline', 'new_boot', 'advanced')",
        "ORDER BY boot_started_at DESC, sequence DESC LIMIT 1",
    ),
    (TENANT_ID, SESSION.id),
)


def _charge_session(session: Session) -> _Statement:
    return _Statement(
        (
            "SELECT stopped_at, tariff_id, tariff_version, currency,",
            "FROM control.sessions WHERE tenant_id = %s AND id = %s FOR NO KEY UPDATE",
        ),
        (TENANT_ID, SESSION.id),
        (session.model_dump(),),
    )


@pytest.mark.parametrize(
    ("wh", "rate", "energy_minor"),
    [(0, 35, 0), (2499, 35, 87), (2500, 35, 88), (2501, 35, 88), (10**15, 10**9, 10**21)],
)
def test_charge_rounds_once_using_frozen_terms_and_replays_stored_result(
    client: TestClient,
    pg: _Postgres,
    auth_headers: dict[str, str],
    wh: int,
    rate: int,
    energy_minor: int,
) -> None:
    session = _BILLABLE.model_copy(update={"energy_minor_per_kwh": rate})
    total = energy_minor + TARIFF.session_fee_minor
    record = _CHARGE.model_copy(
        update={
            "energy_wh": wh,
            "energy_minor_per_kwh": rate,
            "energy_minor": energy_minor,
            "total_minor": total,
        }
    )
    persisted = {
        "tenant_id": TENANT_ID,
        **record.model_dump(),
        "energy_wh": Decimal(wh),
        "energy_minor": Decimal(energy_minor),
        "total_minor": Decimal(total),
    }
    checkpoint = {
        "boot_id": UUID(int=70),
        "boot_started_at": NOW,
        "sequence": 2,
        "occurred_at": NOW + timedelta(seconds=10),
        "cumulative_energy_wh": wh,
        "energy_wh": Decimal(wh),
    }
    pg.expect_scoped(
        _charge_session(session),
        _CHARGE_LOOKUP,
        replace(_CHECKPOINT, rows=(checkpoint,)),
        _Statement(
            ("INSERT INTO control.session_charges", "RETURNING *"),
            (
                TENANT_ID,
                SESSION.id,
                TARIFF.id,
                TARIFF.version,
                TARIFF.currency,
                wh,
                rate,
                energy_minor,
                TARIFF.session_fee_minor,
                total,
            ),
            (persisted,),
        ),
        role="admin",
    )
    first = client.post(_CHARGE_PATH, headers=auth_headers)
    assert first.status_code == 200
    assert first.json() == record.model_dump(mode="json")

    pg.expect_scoped(
        _charge_session(session), replace(_CHARGE_LOOKUP, rows=(persisted,)), role="admin"
    )
    again = client.post(_CHARGE_PATH, headers=auth_headers)
    assert again.status_code == first.status_code
    assert again.content == first.content


@pytest.mark.parametrize(
    ("state", "status", "detail"),
    [
        ("missing", 404, "Session not found"),
        ("active", 409, "Session is not stopped"),
        ("unpriced", 409, "Session has no tariff snapshot"),
        ("unmetered", 409, "Session has no meter baseline"),
    ],
)
def test_charge_requires_stopped_priced_metered_session(
    client: TestClient,
    pg: _Postgres,
    auth_headers: dict[str, str],
    state: str,
    status: int,
    detail: str,
) -> None:
    if state == "missing":
        pg.expect_scoped(replace(_charge_session(_BILLABLE), rows=()), role="admin")
    else:
        session = {"active": _PRICED, "unpriced": STOPPED, "unmetered": _BILLABLE}[state]
        steps = [_charge_session(session), _CHARGE_LOOKUP]
        if state == "unmetered":
            steps.append(_CHECKPOINT)
        pg.expect_scoped(*steps, role="admin")
    response = client.post(_CHARGE_PATH, headers=auth_headers)
    assert response.status_code == status
    assert response.json() == {"detail": detail}


_PERIOD_END = NOW + timedelta(days=31)
_PERIOD = {"period_start": NOW.isoformat(), "period_end": _PERIOD_END.isoformat()}
_INVOICES = f"{_BILLING}/invoices"
_USAGE = f"{_BILLING}/usage"
_INVOICE = Invoice(
    id=UUID(int=60),
    period_start=NOW,
    period_end=_PERIOD_END,
    starts=5,
    completed_sessions=4,
    currency="USD",
    rate_minor_per_completed_session=5,
    total_minor=20,
    created_at=_PERIOD_END + timedelta(seconds=1),
)
_LOCK_USAGE_EXCLUSIVE = _Statement(
    "SELECT pg_catalog.pg_advisory_xact_lock(3, pg_catalog.hashtext(%s))", (str(TENANT_ID),)
)
_OVERLAP = _Statement(
    "SELECT * FROM control.invoices "
    "WHERE tenant_id = %s AND period_start < %s AND period_end > %s LIMIT 1",
    (TENANT_ID, _PERIOD_END, NOW),
)
_CLOSED = _Statement(
    "SELECT %s::timestamptz <= statement_timestamp() AS closed", (_PERIOD_END,), ({"closed": True},)
)


def _usage_events(start: datetime | None, end: datetime | None) -> _Statement:
    return _Statement(
        (
            "count(*) FILTER (WHERE kind = 'started') AS starts",
            "count(*) FILTER (WHERE kind = 'stopped') AS completed_sessions",
            "FROM control.session_events WHERE tenant_id = %s",
            "occurred_at >= %s",
            "occurred_at < %s",
        ),
        (TENANT_ID, start, start, end, end),
        ({"starts": 5, "completed_sessions": 4},),
    )


def test_invoice_reconciles_completed_events_and_replays_equivalent_utc_period(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("herbie.domain.billing.uuid4", Mock(return_value=_INVOICE.id))
    persisted = {"tenant_id": TENANT_ID, **_INVOICE.model_dump(), "total_minor": Decimal(20)}
    pg.expect_scoped(
        _LOCK_USAGE_EXCLUSIVE,
        _OVERLAP,
        _CLOSED,
        _usage_events(NOW, _PERIOD_END),
        _Statement(
            ("INSERT INTO control.invoices", "RETURNING *"),
            (TENANT_ID, _INVOICE.id, NOW, _PERIOD_END, 5, 4, "USD", 5, 20),
            (persisted,),
        ),
        role="admin",
    )
    created = client.post(_INVOICES, headers=auth_headers, json=_PERIOD)
    assert created.status_code == 200
    assert created.json() == _INVOICE.model_dump(mode="json")

    pg.expect_scoped(_LOCK_USAGE_EXCLUSIVE, replace(_OVERLAP, rows=(persisted,)), role="admin")
    equivalent = _PERIOD | {"period_start": "2025-12-31T19:00:00-05:00"}
    again = client.post(_INVOICES, headers=auth_headers, json=equivalent)
    assert again.status_code == created.status_code
    assert again.content == created.content

    pg.expect_scoped(_usage_events(NOW, _PERIOD_END))
    usage = client.get(_USAGE, headers=auth_headers, params=equivalent)
    assert usage.status_code == 200
    assert usage.json() == _INVOICE.model_dump(
        mode="json", include={"period_start", "period_end", "starts", "completed_sessions"}
    )


def test_usage_defaults_to_all_events(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(_usage_events(None, None))
    response = client.get(_USAGE, headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {
        "period_start": None,
        "period_end": None,
        "starts": 5,
        "completed_sessions": 4,
    }


@pytest.mark.parametrize(
    "params", [{"period_start": NOW.isoformat()}, _PERIOD | {"period_end": NOW.isoformat()}]
)
def test_usage_rejects_incomplete_or_inverted_period(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], params: dict[str, str]
) -> None:
    pg.expect_scoped()
    assert client.get(_USAGE, headers=auth_headers, params=params).status_code == 422


@pytest.mark.parametrize(
    "override",
    [
        {"period_start": "2026-01-01T00:00:00"},
        {"period_start": 1_767_225_600},
        {"period_start": "0001-01-01T00:00:00+01:00"},
        {"period_end": NOW.isoformat()},
        {"tenant_id": str(OTHER_TENANT_ID)},
    ],
)
def test_invoice_requires_aware_ordered_period_without_tenant_override(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], override: dict[str, object]
) -> None:
    response = client.post(_INVOICES, headers=auth_headers, json=_PERIOD | override)
    assert response.status_code == 422
    pg.connect.assert_not_awaited()


@pytest.mark.parametrize("case", ["overlap", "not-closed"])
def test_invoice_conflicts_without_recounting_or_inserting(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str], case: str
) -> None:
    if case == "overlap":
        existing = _INVOICE.model_copy(update={"period_start": NOW + timedelta(days=1)})
        pg.expect_scoped(
            _LOCK_USAGE_EXCLUSIVE, replace(_OVERLAP, rows=(existing.model_dump(),)), role="admin"
        )
        detail = "Invoice period overlaps an existing invoice"
    else:
        pg.expect_scoped(
            _LOCK_USAGE_EXCLUSIVE,
            _OVERLAP,
            replace(_CLOSED, rows=({"closed": False},)),
            role="admin",
        )
        detail = "Invoice period has not closed"
    response = client.post(_INVOICES, headers=auth_headers, json=_PERIOD)
    assert response.status_code == 409
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize(("path", "body"), [(_CHARGE_PATH, None), (_INVOICES, _PERIOD)])
def test_billing_finalization_requires_tenant_admin(
    client: TestClient,
    pg: _Postgres,
    auth_headers: dict[str, str],
    path: str,
    body: dict[str, str] | None,
) -> None:
    pg.pending.append(_membership())
    response = client.post(path, headers=auth_headers, json=body)
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("resource", "table", "key", "record"),
    [
        ("charges", "session_charges", "session_id", _CHARGE),
        ("invoices", "invoices", "id", _INVOICE),
    ],
)
def test_billing_lists_are_scoped_and_paginated(
    client: TestClient,
    pg: _Postgres,
    auth_headers: dict[str, str],
    resource: str,
    table: str,
    key: str,
    record: SessionCharge | Invoice,
) -> None:
    after = record.id
    following = record.model_copy(update={key: UUID(int=500)})
    path = f"{_BILLING}/{resource}"
    query = (
        f'FROM "control"."{table}"',
        f'AND (%s::uuid IS NULL OR "{key}" > %s)',
        f'ORDER BY "{key}" LIMIT %s',
    )
    pg.expect_scoped(
        _Statement(query, (TENANT_ID, None, None, 2), (record.model_dump(), following.model_dump()))
    )
    first = client.get(path, headers=auth_headers, params={"limit": 1})
    cursor = f"{TENANT_ID}/{resource}/{after}"
    assert first.json() == {"items": [record.model_dump(mode="json")], "next_cursor": cursor}

    anchor = _Statement(
        f'SELECT 1 FROM "control"."{table}" WHERE tenant_id = %s AND "{key}" = %s',
        (TENANT_ID, after),
        ({"ok": 1},),
    )
    pg.expect_scoped(
        anchor, _Statement(query, (TENANT_ID, after, after, 2), (following.model_dump(),))
    )
    params = {"cursor": cursor, "limit": 1}
    second = client.get(path, headers=auth_headers, params=params)
    assert second.json() == {"items": [following.model_dump(mode="json")], "next_cursor": None}
    pg.expect_scoped(replace(anchor, rows=()))
    assert client.get(path, headers=auth_headers, params=params).status_code == 400


def test_start_rejects_session_during_active_site_maintenance_window(
    client: TestClient, pg: _Postgres, auth_headers: dict[str, str]
) -> None:
    pg.expect_scoped(
        *_idempotency("maint", START_HASH),
        *_lock_charger(CHARGER),
        _lock_site(SITE),
        replace(_UNOCCUPIED, rows=({"occupied": False, "in_maintenance": True},)),
        role="admin",
    )

    response = client.post(
        SESSIONS, headers=auth_headers | {"Idempotency-Key": "maint"}, json=SESSION_BODY
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "Site is currently in a scheduled maintenance window"}


def test_finalize_invoice_uses_configured_platform_session_rate(
    pg: _Postgres,
    signed_tokens: SignedTokens,
    auth_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("herbie.domain.billing.uuid4", Mock(return_value=_INVOICE.id))
    custom_invoice = _INVOICE.model_copy(
        update={"rate_minor_per_completed_session": 8, "total_minor": 32}
    )
    settings = Settings(
        environment="test",
        database_url=SecretStr(DSN),
        oidc_issuer=signed_tokens.issuer,
        oidc_audience=signed_tokens.audience,
        oidc_public_key=signed_tokens.public_key,
        platform_session_rate_minor=8,
        _env_file=None,
    )
    pg.expect_scoped(
        _LOCK_USAGE_EXCLUSIVE,
        _OVERLAP,
        _CLOSED,
        _usage_events(NOW, _PERIOD_END),
        _Statement(
            ("INSERT INTO control.invoices", "RETURNING *"),
            (TENANT_ID, _INVOICE.id, NOW, _PERIOD_END, 5, 4, "USD", 8, 32),
            ({"tenant_id": TENANT_ID, **custom_invoice.model_dump(), "total_minor": Decimal(32)},),
        ),
        role="admin",
    )

    with TestClient(create_app(settings)) as custom_client:
        response = custom_client.post(_INVOICES, headers=auth_headers, json=_PERIOD)

    assert response.status_code == 200
    assert response.json() == custom_invoice.model_dump(mode="json")
