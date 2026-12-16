"""Hosted tenant isolation checks against Compose PostgreSQL and DynamoDB Local."""

import asyncio
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from secrets import token_hex
from time import monotonic, sleep
from uuid import UUID, uuid4

import boto3
import psycopg
import pytest
from botocore.config import Config
from botocore.exceptions import BotoCoreError
from botocore.model import OperationModel
from fastapi.testclient import TestClient
from httpx import Response
from mypy_boto3_dynamodb import DynamoDBClient
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import TupleRow
from pydantic import SecretStr

from auth_tokens import SignedTokens
from herbie.config import Settings
from herbie.main import create_app
from herbie.telemetry.contracts import ChargerStatus, MessageType, TelemetryEvent, TelemetryPayload
from herbie.telemetry.dynamodb import DynamoTelemetryRepository, ensure_telemetry_table
from herbie.telemetry.repository import StoredTelemetry
from herbie.telemetry.topic import TelemetryTopic
from herbie.tenancy.fleet import Charger, Connector, Site, TariffInput
from herbie.tenancy.migrate import MIGRATION_ROLE, SERVING_ROLE

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(
        os.environ.get("HERBIE_RUN_TENANT_SYSTEM_TESTS") != "1",
        reason="set HERBIE_RUN_TENANT_SYSTEM_TESTS=1 with disposable Compose services",
    ),
]

DYNAMODB_ENDPOINT = "http://127.0.0.1:8001"
DATABASE_ROLES = (SERVING_ROLE, MIGRATION_ROLE)


@dataclass(frozen=True, slots=True, repr=False)
class Database:
    bootstrap: str
    serving: str


@dataclass(frozen=True, slots=True)
class Tenant:
    id: UUID
    admin: str
    site: Site
    charger: Charger
    tariff: TariffInput

    def path(self, resource: str) -> str:
        return f"/api/v1/tenants/{self.id}/{resource}"

    def configs(self) -> tuple[tuple[str, Site | Charger | TariffInput], ...]:
        return ("sites", self.site), ("chargers", self.charger), ("tariffs", self.tariff)


def _wait_for[T](probe: Callable[[], T], service: str, retry: type[Exception]) -> T:
    deadline = monotonic() + 45
    while True:
        try:
            return probe()
        except retry as error:
            if monotonic() >= deadline:
                raise AssertionError(f"{service} is not ready on its Compose port") from error
            sleep(0.25)


@pytest.fixture(scope="module")
def database() -> Iterator[Database]:
    role = os.environ.get("POSTGRES_USER") or "herbie"
    maintenance = make_conninfo(
        host="127.0.0.1",
        hostaddr="127.0.0.1",
        port=5432,
        dbname="postgres",
        user=role,
        password=os.environ.get("POSTGRES_PASSWORD") or "local_only",
        connect_timeout=2,
    )
    name = f"herbie_tenant_system_{uuid4().hex}"
    bootstrap = make_conninfo(maintenance, dbname=name)
    migration = make_conninfo(bootstrap, user=MIGRATION_ROLE, password=f"migration-{token_hex(24)}")
    serving = make_conninfo(bootstrap, user=SERVING_ROLE, password=f"api-{token_hex(24)}")
    with _wait_for(
        lambda: psycopg.connect(maintenance, autocommit=True),
        "PostgreSQL at 127.0.0.1:5432 (check Compose POSTGRES_USER and POSTGRES_PASSWORD)",
        psycopg.OperationalError,
    ) as root:
        locked = root.execute(
            "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtext('herbie_tenant_system'))"
        ).fetchone()
        if locked != (True,):
            pytest.fail("Another tenant system test is using this PostgreSQL cluster")
        existing = root.execute(
            "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname IN (%s, %s)", DATABASE_ROLES
        ).fetchall()
        # The migration CLI would otherwise refresh these cluster-wide passwords.
        if existing:
            pytest.fail(f"Use a disposable cluster without existing tenancy roles: {existing}")
        root.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            urls = {
                "HERBIE_BOOTSTRAP_DATABASE_URL": bootstrap,
                "HERBIE_MIGRATION_DATABASE_URL": migration,
                "HERBIE_DATABASE_URL": serving,
            }
            env = {key: value for key, value in os.environ.items() if key not in urls}
            cli = [sys.executable, "-m", "herbie.tenancy.migrate"]
            for args, overrides in (
                (["--provision"], urls),
                ([], {"HERBIE_MIGRATION_DATABASE_URL": migration}),
            ):
                result = subprocess.run(
                    [*cli, *args],
                    env=env | overrides,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                assert result.returncode == 0, result.stderr or result.stdout
                output = result.stdout.strip()
                if args:
                    assert output.startswith("Applied migrations: 0001_control.sql"), output
                else:
                    assert output == "No pending migrations."
            yield Database(bootstrap, serving)
        finally:
            root.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
            root.execute(
                sql.SQL("DROP ROLE IF EXISTS {}, {}").format(*map(sql.Identifier, DATABASE_ROLES))
            )


@pytest.fixture(scope="module")
def tenant_settings(database: Database, signed_tokens: SignedTokens) -> Settings:
    return Settings(
        database_url=SecretStr(database.serving),
        oidc_issuer=signed_tokens.issuer,
        oidc_audience=signed_tokens.audience,
        oidc_public_key=signed_tokens.public_key,
        dynamodb_endpoint=DYNAMODB_ENDPOINT,
    )


def _client(settings: Settings, repository: DynamoTelemetryRepository | None = None) -> TestClient:
    # psycopg's async connections require a selector loop on Windows.
    return TestClient(
        create_app(settings, telemetry_repository=repository),
        backend_options={"loop_factory": asyncio.SelectorEventLoop},
    )


def _bearer(tokens: SignedTokens, subject: str, **claims: object) -> dict[str, str]:
    token = tokens.issue(claims={"sub": subject, **claims})
    return {"Authorization": f"Bearer {token}"}


def _expect(response: Response, status: int = 200) -> Response:
    assert response.status_code == status, (
        f"{response.request.method} {response.request.url}: expected HTTP {status}, "
        f"got {response.status_code}: {response.text}"
    )
    return response


@pytest.fixture(scope="module")
def fleet(
    database: Database, tenant_settings: Settings, signed_tokens: SignedTokens
) -> list[Tenant]:
    tenants = []
    tariff_id = uuid4()
    for index, (subject, currency) in enumerate(
        ((signed_tokens.subject, "USD"), ("south-operator", "EUR"), ("west-operator", "GBP")),
        start=1,
    ):
        name = f"Synthetic fleet {index}"
        site = Site(
            id=uuid4(),
            name=f"{name} site",
            power_limit_w=50_000 * index,
            offline_alert_after_s=60 * index,
        )
        charger = Charger(
            id=uuid4(),
            site_id=site.id,
            name=f"{name} charger",
            power_limit_w=7_200 * index,
            connectors=[Connector(id=1, power_limit_w=7_200 * index)],
        )
        tariff = TariffInput(
            id=tariff_id,
            name=f"{name} tariff",
            currency=currency,
            energy_minor_per_kwh=20 * index,
        )
        tenants.append(Tenant(uuid4(), subject, site, charger, tariff))

    first, second, third = tenants
    principals = {tenant.admin: uuid4() for tenant in tenants}
    memberships = [(tenant.id, principals[tenant.admin], "admin", True) for tenant in tenants]
    memberships.extend(
        [
            (first.id, principals[second.admin], "viewer", True),
            (third.id, principals[first.admin], "admin", False),
        ]
    )
    with psycopg.connect(database.bootstrap) as root, root.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO control.tenants (tenant_id, name) VALUES (%s, %s)",
            [(tenant.id, tenant.site.name) for tenant in tenants],
        )
        cursor.executemany(
            "INSERT INTO control.principals (principal_id, issuer, subject) VALUES (%s, %s, %s)",
            [(pk, signed_tokens.issuer, subject) for subject, pk in principals.items()],
        )
        cursor.executemany(
            "INSERT INTO control.memberships (tenant_id, principal_id, access_role, active) "
            "VALUES (%s, %s, %s, %s)",
            memberships,
        )

    with _client(tenant_settings) as client:
        for tenant in tenants:
            headers = _bearer(signed_tokens, tenant.admin)
            for resource, record in tenant.configs():
                body = record.model_dump(mode="json")
                response = client.post(tenant.path(resource), json=body, headers=headers)
                if resource == "tariffs":
                    assert _expect(response, 201).json() == (body | {"version": 1})
                else:
                    assert _expect(response).json() == body
    return tenants


@pytest.fixture
def dynamodb_table() -> Iterator[tuple[DynamoDBClient, str]]:
    table = f"herbie-tenant-system-{uuid4().hex}"
    with closing(
        boto3.client(
            "dynamodb",
            endpoint_url=DYNAMODB_ENDPOINT,
            region_name="us-east-1",
            aws_access_key_id="local",
            aws_secret_access_key="local",
            config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}),
        )
    ) as dynamodb:
        _wait_for(dynamodb.list_tables, f"DynamoDB Local at {DYNAMODB_ENDPOINT}", BotoCoreError)
        try:
            ensure_telemetry_table(dynamodb, table)
            yield dynamodb, table
        finally:
            with suppress(dynamodb.exceptions.ResourceNotFoundException):
                dynamodb.delete_table(TableName=table)


def test_migration_provisions_separate_roles(database: Database) -> None:
    with psycopg.connect(database.bootstrap) as root:
        roles = root.execute(
            """
            SELECT rolname, rolcanlogin, rolsuper, rolinherit, rolcreatedb, rolcreaterole,
                   rolreplication, rolbypassrls
            FROM pg_catalog.pg_roles WHERE rolname IN (%s, %s) ORDER BY rolname
            """,
            DATABASE_ROLES,
        ).fetchall()
        flags = (True, False, False, False, False, False, False)
        assert roles == [(role, *flags) for role in DATABASE_ROLES]
        memberships = root.execute(
            """
            SELECT 1 FROM pg_catalog.pg_auth_members
            WHERE roleid IN (%s::regrole, %s::regrole) OR member IN (%s::regrole, %s::regrole)
            """,
            DATABASE_ROLES * 2,
        ).fetchall()
        assert not memberships
        owned_by_api = root.execute(
            """
            SELECT 1 FROM pg_catalog.pg_shdepend
            WHERE refclassid = 'pg_catalog.pg_authid'::regclass
              AND refobjid = %s::regrole AND deptype = 'o'
            """,
            (SERVING_ROLE,),
        ).fetchall()
        assert not owned_by_api
        schemas = root.execute(
            """
            SELECT nspname, pg_get_userbyid(nspowner) FROM pg_catalog.pg_namespace
            WHERE nspname IN ('control', 'herbie_migrations') ORDER BY nspname
            """
        ).fetchall()
        assert schemas == [("control", MIGRATION_ROLE), ("herbie_migrations", MIGRATION_ROLE)]
        relation_owners = root.execute(
            """
            SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname IN ('control', 'herbie_migrations')
            """
        ).fetchall()
        assert relation_owners == [(MIGRATION_ROLE,)]
        history = root.execute(
            "SELECT version FROM herbie_migrations.schema_migrations ORDER BY version",
        ).fetchall()
        assert history == [
            ("0001_control.sql",),
            ("0002_sessions_and_power.sql",),
            ("0003_billing.sql",),
        ]
        bootstrap_role = root.info.user

    with psycopg.connect(database.serving, autocommit=True) as conn:
        identity = conn.execute(
            """
            SELECT current_user, session_user,
                   has_database_privilege(current_database(), 'CREATE'),
                   has_database_privilege(current_database(), 'TEMPORARY')
            """
        ).fetchone()
        assert identity == (SERVING_ROLE, SERVING_ROLE, False, False)
        for role in (MIGRATION_ROLE, bootstrap_role):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT version FROM herbie_migrations.schema_migrations")


def _assert_unscoped(conn: psycopg.Connection[TupleRow]) -> None:
    assert conn.execute("SELECT control.current_tenant()").fetchone() == (None,)
    for table in ("sites", "chargers", "connectors", "tariffs"):
        query = sql.SQL("SELECT 1 FROM control.{} LIMIT 1").format(sql.Identifier(table))
        assert conn.execute(query).fetchone() is None, f"unscoped SQL can see control.{table}"


def test_rls_and_append_only_tariffs(
    database: Database, fleet: list[Tenant], signed_tokens: SignedTokens
) -> None:
    first, second, third = fleet
    issuer = signed_tokens.issuer
    with psycopg.connect(database.serving, autocommit=True) as conn:
        _assert_unscoped(conn)
        for claim_issuer, subject, tenant, expected in (
            (issuer, first.admin, first, [(first.id, "admin")]),
            (issuer, second.admin, first, [(first.id, "viewer")]),
            (issuer, first.admin, second, []),
            (issuer, first.admin, third, []),
            ("https://other.test/issuer", first.admin, first, []),
        ):
            resolved = conn.execute(
                "SELECT tenant_id, access_role FROM control.resolve_membership(%s, %s, %s)",
                (claim_issuer, subject, tenant.id),
            ).fetchall()
            assert resolved == expected, (claim_issuer, subject, tenant.id)

        set_scope = "SELECT pg_catalog.set_config('app.tenant_id', %s, true)"
        with conn.transaction():
            conn.execute(set_scope, (str(first.id),))
            visible = conn.execute("SELECT tenant_id, id FROM control.sites").fetchall()
            assert visible == [(first.id, first.site.id)]
            updated = conn.execute(
                "UPDATE control.sites SET name = 'wrong tenant' WHERE tenant_id = %s AND id = %s",
                (second.id, second.site.id),
            ).rowcount
            assert updated == 0
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"),
                conn.transaction(),
            ):
                conn.execute(
                    "INSERT INTO control.sites (tenant_id, id, name, power_limit_w) "
                    "VALUES (%s, %s, 'wrong tenant', 10000)",
                    (second.id, uuid4()),
                )
            with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                conn.execute(
                    "INSERT INTO control.chargers (tenant_id, id, site_id, name, power_limit_w) "
                    "VALUES (%s, %s, %s, 'foreign site', 7200)",
                    (first.id, uuid4(), second.site.id),
                )
            with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                conn.execute(
                    "INSERT INTO control.connectors (tenant_id, charger_id, connector_id, "
                    "power_limit_w) VALUES (%s, %s, 1, 7200)",
                    (first.id, second.charger.id),
                )
            for query in (
                "UPDATE control.tariffs SET energy_minor_per_kwh = 0 WHERE id = %s AND version = 1",
                "DELETE FROM control.tariffs WHERE id = %s AND version = 1",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                    conn.execute(query, (first.tariff.id,))
            tariffs = conn.execute(
                "SELECT tenant_id, energy_minor_per_kwh FROM control.tariffs "
                "WHERE id = %s AND version = 1",
                (first.tariff.id,),
            ).fetchall()
            assert tariffs == [(first.id, first.tariff.energy_minor_per_kwh)]
        _assert_unscoped(conn)

        with conn.transaction() as rollback:
            conn.execute(set_scope, (str(second.id),))
            site = conn.execute(
                "SELECT tenant_id, name FROM control.sites WHERE id = %s", (second.site.id,)
            ).fetchone()
            assert site == (second.id, second.site.name)
            raise psycopg.Rollback(rollback)
        _assert_unscoped(conn)


def test_fleet_api_resolves_membership_and_rejects_foreign_inputs(
    fleet: list[Tenant], tenant_settings: Settings, signed_tokens: SignedTokens
) -> None:
    first, second, third = fleet
    admin = _bearer(signed_tokens, first.admin)
    viewer = _bearer(signed_tokens, second.admin, tenant_id=str(first.id), roles=["admin"])
    with _client(tenant_settings) as client:
        for tenant in fleet:
            headers = _bearer(signed_tokens, tenant.admin)
            for resource, record in tenant.configs():
                body = record.model_dump(mode="json")
                expected = body | {"version": 1} if resource == "tariffs" else body
                page = {"items": [expected], "next_cursor": None}
                path = tenant.path(resource)
                assert _expect(client.get(path, headers=headers)).json() == page
                if tenant is first:
                    assert _expect(client.get(path, headers=viewer)).json() == page
                    _expect(client.post(path, json=body, headers=viewer), 403)
                    foreign_body = body | {"tenant_id": str(second.id)}
                    _expect(client.post(path, json=foreign_body, headers=admin), 422)

        for invalid in (
            _bearer(SignedTokens(), first.admin),
            _bearer(signed_tokens, first.admin, iss="https://other.test/issuer"),
            _bearer(signed_tokens, first.admin, aud="other-api"),
        ):
            response = _expect(client.get(first.path("sites"), headers=invalid), 401)
            assert response.headers["WWW-Authenticate"] == "Bearer"

        # Neither an admin claim nor a valid signature grants a missing or suspended membership.
        site_body = first.site.model_dump(mode="json")
        for tenant in (second, third):
            claimed = _bearer(signed_tokens, first.admin, tenant_id=str(tenant.id), roles=["admin"])
            path = tenant.path("sites")
            _expect(client.get(path, headers=claimed), 404)
            _expect(client.post(path, json=site_body, headers=claimed), 404)

        foreign_charger = first.charger.model_dump(mode="json") | {"site_id": str(second.site.id)}
        _expect(client.post(first.path("chargers"), json=foreign_charger, headers=admin), 409)
        assert _expect(client.get(first.path("chargers"), headers=admin)).json()["items"] == [
            first.charger.model_dump(mode="json")
        ]

        new_tariff = first.tariff.model_dump(mode="json") | {"energy_minor_per_kwh": 99}
        tariffs = first.path("tariffs")
        appended = _expect(client.post(tariffs, json=new_tariff, headers=admin), 201).json()
        assert appended == new_tariff | {"version": 2}
        assert _expect(client.get(tariffs, headers=admin)).json()["items"] == [appended]

        second_admin = _bearer(signed_tokens, second.admin)
        extra_site = second.site.model_copy(update={"id": uuid4(), "name": "Second synthetic site"})
        sites = second.path("sites")
        _expect(client.post(sites, json=extra_site.model_dump(mode="json"), headers=second_admin))
        page = _expect(client.get(sites, params={"limit": 1}, headers=second_admin)).json()
        cursor = page["next_cursor"]
        assert isinstance(cursor, str) and cursor
        next_page = _expect(
            client.get(sites, params={"limit": 1, "cursor": cursor}, headers=second_admin)
        ).json()
        assert [item["id"] for item in page["items"] + next_page["items"]] == sorted(
            (str(second.site.id), str(extra_site.id))
        )
        assert next_page["next_cursor"] is None
        _expect(client.get(first.path("sites"), params={"cursor": cursor}, headers=admin), 400)
        rebound = f"{first.id}/sites/{second.site.id}"
        _expect(client.get(first.path("sites"), params={"cursor": rebound}, headers=admin), 400)
        chargers = second.path("chargers")
        _expect(client.get(chargers, params={"cursor": cursor}, headers=second_admin), 400)


def _reading(tenant_id: UUID, charger_id: UUID, connector_id: int = 1) -> TelemetryEvent:
    now = datetime.now(UTC)
    payload = TelemetryPayload(
        cumulative_energy_wh=100, power_w=7_200, status=ChargerStatus.CHARGING
    )
    return TelemetryEvent(
        schema_version="1.0",
        message_id=uuid4(),
        message_type=MessageType.TELEMETRY_REPORTED,
        occurred_at=now,
        sent_at=now,
        boot_id=uuid4(),
        boot_started_at=now,
        sequence=1,
        tenant_id=tenant_id,
        charger_id=charger_id,
        connector_id=connector_id,
        payload=payload,
    )


async def _store_readings(
    repository: DynamoTelemetryRepository, events: list[TelemetryEvent]
) -> None:
    expected: dict[UUID, set[UUID]] = {}
    for event in events:
        result = await repository.store(
            StoredTelemetry(
                event=event,
                topic=TelemetryTopic.for_device(event.tenant_id, event.charger_id),
                received_at=event.sent_at,
                fingerprint=event.semantic_fingerprint(),
            )
        )
        assert result.created and result.latest_updated, event.message_id
        expected.setdefault(event.tenant_id, set()).add(event.message_id)

    # Wait for orphaned rows too, so filtering them out at the HTTP boundary is non-vacuous.
    deadline = monotonic() + 30
    while True:
        actual = {}
        for tenant in expected:
            readings = await repository.list_latest_for_tenant(tenant)
            actual[tenant] = {reading.event.message_id for reading in readings}
        if actual == expected:
            return
        assert monotonic() < deadline, f"latest index did not catch up: {actual=}, {expected=}"
        await asyncio.sleep(0.25)


def test_latest_telemetry_requires_authorized_fleet_scope(
    fleet: list[Tenant],
    tenant_settings: Settings,
    signed_tokens: SignedTokens,
    dynamodb_table: tuple[DynamoDBClient, str],
) -> None:
    first, second, third = fleet
    dynamodb, table = dynamodb_table
    repository = DynamoTelemetryRepository(dynamodb, table)
    readings = [_reading(tenant.id, tenant.charger.id) for tenant in fleet]
    orphans = [_reading(first.id, second.charger.id), _reading(first.id, first.charger.id, 2)]
    asyncio.run(_store_readings(repository, readings + orphans))

    calls: list[str] = []

    def record(model: OperationModel, **_: object) -> None:
        calls.append(model.name)

    dynamodb.meta.events.register("before-parameter-build.dynamodb", record)
    with _client(tenant_settings, repository) as client:
        for tenant, reading in zip(fleet, readings, strict=True):
            subject = second.admin if tenant is first else tenant.admin
            headers = _bearer(signed_tokens, subject)
            expected = {"items": [reading.model_dump(mode="json")], "next_cursor": None}
            detail = tenant.path(f"chargers/{tenant.charger.id}/latest")
            assert _expect(client.get(detail, headers=headers)).json() == expected
            latest = _expect(client.get(tenant.path("chargers/latest"), headers=headers))
            assert latest.json() == expected
        assert calls == ["GetItem", "Query"] * len(fleet)
        calls.clear()

        admin = _bearer(signed_tokens, first.admin)
        list_path = first.path("chargers/latest")
        denied = [
            (first.path(f"chargers/{second.charger.id}/latest"), admin, {}, 404),
            (list_path, admin, {"cursor": f"{second.id}/latest/{second.charger.id}"}, 400),
            (list_path, admin, {"cursor": f"{first.id}/latest/{second.charger.id}"}, 400),
        ]
        for tenant, headers, status in (
            (first, {}, 401),
            (second, admin, 404),
            (third, admin, 404),
        ):
            denied.extend(
                [
                    (tenant.path("chargers/latest"), headers, {}, status),
                    (tenant.path(f"chargers/{tenant.charger.id}/latest"), headers, {}, status),
                ]
            )
        for path, headers, params, status in denied:
            _expect(client.get(path, headers=headers, params=params), status)
            assert not calls, f"denied request to {path} called DynamoDB: {calls}"
