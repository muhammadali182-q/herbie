"""Bounded operations evidence against the real ASGI app and disposable PostgreSQL."""

import asyncio
import json
import os
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import ceil
from pathlib import Path
from platform import platform, python_version
from secrets import token_hex
from time import perf_counter
from typing import Literal
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient, HTTPError
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, SecretStr

from auth_tokens import SignedTokens
from herbie.config import Settings
from herbie.domain.sessions import Session
from herbie.main import create_app
from herbie.tenancy import migrate as migrations

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(
        os.environ.get("HERBIE_RUN_OPERATIONS_EVIDENCE") != "1",
        reason="set HERBIE_RUN_OPERATIONS_EVIDENCE=1 on a disposable Compose cluster",
    ),
]

_SCHEMA_N = ("0001_control.sql", "0002_sessions_and_power.sql")
_BILLING_MIGRATION = "0003_billing.sql"
_SCHEMA_N_PLUS_1 = (*_SCHEMA_N, _BILLING_MIGRATION)
_BILLING_TABLES = ("invoices", "session_charges", "session_meter_decisions")
_CONNECTOR_W = 7_200
_WARMUP_WAVES = 2
_MEASURED_WAVES = 50
_REQUEST_TIMEOUT_S = 5


@dataclass(frozen=True, slots=True, repr=False)
class _Database:
    bootstrap: str
    migration: str
    serving: str
    server_version: int


@pytest.fixture(scope="module")
def operations_bootstrap() -> Iterator[str]:
    password = os.environ.get("POSTGRES_PASSWORD")
    if not password:
        pytest.fail("Set POSTGRES_PASSWORD for the disposable operations Compose service")
    dsn = make_conninfo(
        host="127.0.0.1",
        hostaddr="127.0.0.1",
        port=5432,
        dbname="herbie_operations",
        user="herbie_operations_bootstrap",
        password=password,
        connect_timeout=5,
        options="-c statement_timeout=5000 -c lock_timeout=3000",
    )
    with psycopg.connect(dsn, autocommit=True) as root:
        lock = root.execute(
            "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtext('herbie_operations'))"
        ).fetchone()
        assert lock == (True,), "Another operations evidence run is using this cluster"
        existing = root.execute(
            "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname IN (%s, %s)",
            (migrations.MIGRATION_ROLE, migrations.SERVING_ROLE),
        ).fetchall()
        assert not existing, "Use a fresh operations Compose volume without existing tenancy roles"
        yield dsn


@pytest.fixture
def operations_database(operations_bootstrap: str) -> _Database:
    name = f"herbie_operations_{uuid4().hex}"
    with psycopg.connect(operations_bootstrap, autocommit=True) as root:
        root.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        server_version = root.info.server_version

    bootstrap = make_conninfo(operations_bootstrap, dbname=name)
    migration = make_conninfo(bootstrap, user=migrations.MIGRATION_ROLE, password=token_hex(24))
    serving = make_conninfo(bootstrap, user=migrations.SERVING_ROLE, password=token_hex(24))
    migrations.provision(bootstrap, migration, serving)
    # The workflow removes the entire disposable volume, not individual migrations.
    return _Database(bootstrap, migration, serving, server_version)


@pytest.fixture
def current_database(operations_database: _Database) -> _Database:
    assert migrations.migrate(operations_database.migration) == list(_SCHEMA_N_PLUS_1)
    return operations_database


@dataclass(frozen=True, slots=True)
class _Tenant:
    id: UUID
    site_id: UUID
    charger_id: UUID
    admin_id: UUID
    name: str

    @property
    def subject(self) -> str:
        return f"{self.name}-admin"

    def path(self, resource: str) -> str:
        return f"/api/v1/tenants/{self.id}/{resource}"


def _seed_tenant(
    database: _Database, tokens: SignedTokens, name: str, *, connectors: int = 1
) -> _Tenant:
    tenant = _Tenant(uuid4(), uuid4(), uuid4(), uuid4(), name)
    power_limit = _CONNECTOR_W * connectors
    with psycopg.connect(database.bootstrap) as root, root.cursor() as cursor:
        root.execute(
            "INSERT INTO control.tenants (tenant_id, name) VALUES (%s, %s)", (tenant.id, name)
        )
        for principal, role in ((tenant.admin_id, "admin"), (uuid4(), "viewer")):
            root.execute(
                "INSERT INTO control.principals (principal_id, issuer, subject) "
                "VALUES (%s, %s, %s)",
                (principal, tokens.issuer, f"{name}-{role}"),
            )
            root.execute(
                "INSERT INTO control.memberships (tenant_id, principal_id, access_role) "
                "VALUES (%s, %s, %s)",
                (tenant.id, principal, role),
            )
        root.execute(
            "INSERT INTO control.sites (tenant_id, id, name, power_limit_w) "
            "VALUES (%s, %s, %s, %s)",
            (tenant.id, tenant.site_id, name, power_limit),
        )
        root.execute(
            "INSERT INTO control.chargers (tenant_id, id, site_id, name, power_limit_w) "
            "VALUES (%s, %s, %s, %s, %s)",
            (tenant.id, tenant.charger_id, tenant.site_id, name, power_limit),
        )
        cursor.executemany(
            "INSERT INTO control.connectors (tenant_id, charger_id, connector_id, power_limit_w) "
            "VALUES (%s, %s, %s, %s)",
            [(tenant.id, tenant.charger_id, i, _CONNECTOR_W) for i in range(1, connectors + 1)],
        )
    return tenant


def _app(database: _Database, tokens: SignedTokens) -> FastAPI:
    return create_app(
        Settings(
            environment="operations-evidence",
            log_level="INFO",
            database_url=SecretStr(database.serving),
            oidc_issuer=tokens.issuer,
            oidc_audience=tokens.audience,
            oidc_public_key=tokens.public_key,
        )
    )


def _client(database: _Database, tokens: SignedTokens) -> TestClient:
    return TestClient(
        _app(database, tokens), backend_options={"loop_factory": asyncio.SelectorEventLoop}
    )


def _bearer(tokens: SignedTokens, subject: str, **claims: object) -> dict[str, str]:
    token = tokens.issue(claims={"sub": subject, **claims})
    return {"Authorization": f"Bearer {token}"}


def _start_body(tenant: _Tenant, connector: int = 1) -> dict[str, str | int]:
    return {"charger_id": str(tenant.charger_id), "connector_id": connector, "weight": 1}


def _write_report(
    tmp_path: Path, filename: str, database: _Database, measurements: dict[str, object]
) -> None:
    directory = Path(os.environ.get("HERBIE_OPERATIONS_EVIDENCE_DIR") or tmp_path)
    directory.mkdir(parents=True, exist_ok=True)
    report = {
        "commit": os.environ.get("GITHUB_SHA"),
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "recorded_at_utc": datetime.now(UTC).isoformat(),
        "platform": platform(),
        "python": python_version(),
        "postgresql_server_version_num": database.server_version,
        **measurements,
    }
    (directory / filename).write_text(f"{json.dumps(report, indent=2)}\n", encoding="utf-8")


@dataclass(frozen=True, slots=True, repr=False)
class _Probe:
    name: str
    target: _Tenant
    headers: dict[str, str]
    status: int
    denial: str | None = None


@dataclass(frozen=True, slots=True)
class _Sample:
    probe: str
    elapsed_ms: float
    status: int | None
    error: str | None = None


async def _sample(api: AsyncClient, probe: _Probe, connector: int) -> _Sample:
    headers = probe.headers | {"Idempotency-Key": f"latency-{probe.name}-{connector}"}
    path = probe.target.path("sessions")
    body = _start_body(probe.target, connector)
    started = perf_counter()
    try:
        async with asyncio.timeout(_REQUEST_TIMEOUT_S):
            response = await api.post(path, json=body, headers=headers)
    except (TimeoutError, HTTPError) as error:
        return _Sample(probe.name, (perf_counter() - started) * 1000, None, type(error).__name__)
    elapsed_ms = (perf_counter() - started) * 1000
    if response.status_code != probe.status:
        return _Sample(probe.name, elapsed_ms, response.status_code, "unexpected_status")

    try:
        if probe.denial is not None:
            content: object = response.json()
            valid = content == {"detail": probe.denial} and (
                probe.status != 401 or response.headers.get("WWW-Authenticate") == "Bearer"
            )
        else:
            session = Session.model_validate_json(response.content)
            valid = (
                session.state == "active"
                and session.stopped_at is None
                and session.site_id == probe.target.site_id
                and session.charger_id == probe.target.charger_id
                and session.connector_id == connector
                and session.weight == 1
            )
    except ValueError:
        valid = False
    return _Sample(
        probe.name, elapsed_ms, response.status_code, None if valid else "unexpected_body"
    )


@dataclass(frozen=True, slots=True)
class _LatencyStats:
    attempts: int
    statuses: dict[int, int]
    errors: int
    errors_by_kind: dict[str, int]
    p50_ms: float
    p95_ms: float
    p99_ms: float


def _latency_stats(samples: list[_Sample]) -> _LatencyStats:
    ordered = sorted(sample.elapsed_ms for sample in samples)
    count = len(ordered)
    errors = Counter(sample.error for sample in samples if sample.error is not None)
    return _LatencyStats(
        count,
        dict(Counter(sample.status for sample in samples if sample.status is not None)),
        errors.total(),
        dict(errors),
        ordered[ceil(0.50 * count) - 1],
        ordered[ceil(0.95 * count) - 1],
        ordered[ceil(0.99 * count) - 1],
    )


def test_authorization_latency(
    current_database: _Database, signed_tokens: SignedTokens, tmp_path: Path
) -> None:
    total_waves = _WARMUP_WAVES + _MEASURED_WAVES
    owner = _seed_tenant(current_database, signed_tokens, "owner", connectors=total_waves)
    other = _seed_tenant(current_database, signed_tokens, "other")
    admin = _bearer(signed_tokens, owner.subject)
    viewer = _bearer(signed_tokens, f"{owner.name}-viewer")
    invalid = _bearer(signed_tokens, owner.subject, aud="other-audience")
    probes = (
        _Probe("allowed_start", owner, admin, 201),
        _Probe("foreign_tenant", other, admin, 404, "Tenant not found"),
        _Probe("viewer_write", owner, viewer, 403, "Tenant administrator required"),
        _Probe("wrong_audience", owner, invalid, 401, "Invalid bearer token"),
    )
    app = _app(current_database, signed_tokens)

    async def measure() -> tuple[list[_Sample], list[_Sample], float]:
        async def wave(api: AsyncClient, connector: int) -> list[_Sample]:
            return await asyncio.gather(
                *(
                    _sample(api, probe, connector if probe.target == owner else 1)
                    for probe in probes
                )
            )

        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://testserver") as api:
            warmup = []
            for connector in range(1, _WARMUP_WAVES + 1):
                warmup.extend(await wave(api, connector))
            measured = []
            started = perf_counter()
            for connector in range(_WARMUP_WAVES + 1, total_waves + 1):
                measured.extend(await wave(api, connector))
            return warmup, measured, perf_counter() - started

    warmup, measured, duration = asyncio.run(measure(), loop_factory=asyncio.SelectorEventLoop)
    with psycopg.connect(current_database.bootstrap) as root:
        sessions = root.execute(
            "SELECT tenant_id, connector_id, state FROM control.sessions ORDER BY connector_id"
        ).fetchall()
    durable_match = sessions == [(owner.id, i, "active") for i in range(1, total_waves + 1)]
    overall = _latency_stats(measured)
    by_probe = {
        probe.name: _latency_stats([sample for sample in measured if sample.probe == probe.name])
        for probe in probes
    }
    warmup_errors = sum(sample.error is not None for sample in warmup)
    correct = durable_match and warmup_errors == overall.errors == 0
    allowed_p95 = by_probe["allowed_start"].p95_ms
    _write_report(
        tmp_path,
        "authorization-latency.json",
        current_database,
        {
            "scope": "in-process ASGI and Compose PostgreSQL on loopback",
            "route": "POST /api/v1/tenants/{tenant_id}/sessions",
            "migrations": _SCHEMA_N_PLUS_1,
            "workload": {
                "shape": "closed-loop waves with one request per probe, no retries",
                "tenants": 2,
                "connectors_per_tenant": [total_waves, 1],
                "concurrency_limit": len(probes),
                "warmup_waves": _WARMUP_WAVES,
                "measured_waves": _MEASURED_WAVES,
                "request_timeout_s": _REQUEST_TIMEOUT_S,
                "expected_status_by_probe": {probe.name: probe.status for probe in probes},
            },
            "measured_duration_s": duration,
            "attempts_per_second": len(measured) / duration,
            "percentile_method": "empirical nearest rank over all attempts in the population",
            "overall": asdict(overall),
            "by_probe": {name: asdict(stats) for name, stats in by_probe.items()},
            "warmup_errors": warmup_errors,
            "durable_session_rows": len(sessions),
            "durable_sessions_match": durable_match,
            "allowed_start_p95_below_1000_ms": allowed_p95 < 1_000 if correct else None,
            "samples": [asdict(sample) for sample in measured],
        },
    )
    assert warmup_errors == overall.errors == 0, (warmup_errors, by_probe)
    assert durable_match, "Unexpected durable sessions after the authorization workload"
    assert allowed_p95 < 1_000, f"Allowed-start p95 was {allowed_p95:.3f} ms"


def test_tenant_denial_observability(
    current_database: _Database,
    signed_tokens: SignedTokens,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    requester = _seed_tenant(current_database, signed_tokens, "requester")
    target = _seed_tenant(current_database, signed_tokens, "target")
    owner = _bearer(signed_tokens, target.subject)
    foreign = _bearer(signed_tokens, requester.subject)
    path = target.path("sessions")
    with _client(current_database, signed_tokens) as api:
        start = api.post(
            path, json=_start_body(target), headers=owner | {"Idempotency-Key": "drill"}
        )
        assert start.status_code == 201
        active = Session.model_validate_json(start.content)
        assert active.state == "active"
        capsys.readouterr()

        injected_at = datetime.now(UTC)
        injected = perf_counter()
        denial = api.get(path, headers=foreign)
        lines = capsys.readouterr().out.splitlines()
        records: list[dict[str, object]] = [
            json.loads(line) for line in lines if line.startswith("{")
        ]
        events = [record for record in records if record.get("event") == "tenant_access_denied"]
        event = events[0] if len(events) == 1 else {}
        timestamp = event.get("timestamp")
        matched = (
            event.get("reason") == "membership"
            and event.get("level") == "info"
            and isinstance(timestamp, str)
            and datetime.fromisoformat(timestamp).utcoffset() == timedelta(0)
        )
        detected = perf_counter()
        detected_at = datetime.now(UTC)
        detection_ms = (detected - injected) * 1000 if matched else None

        live = api.get("/health/live")
        ready = api.get("/health/ready")
        legitimate = api.get(path, headers=owner)
        same_session = legitimate.status_code == 200 and legitimate.json() == {
            "items": [active.model_dump(mode="json")],
            "next_cursor": None,
        }
        concealed = denial.status_code == 404 and denial.json() == {"detail": "Tenant not found"}
        healthy = (
            live.status_code == 200
            and live.json().get("status") == "ok"
            and ready.status_code == 200
            and ready.json().get("status") == "ready"
        )
        response_ms = (perf_counter() - detected) * 1000 if matched else None
        _write_report(
            tmp_path,
            "observability-drill.json",
            current_database,
            {
                "scope": "local stdout and ASGI responses; no cloud metrics or log retention",
                "trigger": "one GET of another synthetic tenant's sessions using a valid JWT",
                "injected_at_utc": injected_at.isoformat(),
                "denial_status": denial.status_code,
                "concealed": concealed,
                "denial_event_count": len(events),
                "signal": (
                    {key: event[key] for key in ("event", "level", "reason", "timestamp")}
                    if matched
                    else None
                ),
                "detected_at_utc": detected_at.isoformat() if matched else None,
                "injection_to_local_detection_ms": detection_ms,
                "response": {
                    "runbook": "docs/runbooks/operations.md#incident",
                    "action": "stop after one probe; check process health and tenant scope",
                    "live_status": live.status_code,
                    "ready_status": ready.status_code,
                    "process_health_ok": healthy,
                    "legitimate_read_status": legitimate.status_code,
                    "same_active_session": same_session,
                    "local_detection_to_checks_ms": response_ms,
                },
            },
        )
    assert concealed and healthy and same_session
    assert matched, "Expected one local tenant_access_denied event with reason membership"


_N_SESSION_COLUMNS = "id, site_id, charger_id, connector_id, state, weight, started_at, stopped_at"


class _SessionN(BaseModel):
    """Only fields present at the sessions migration, not a historical application model."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    site_id: UUID
    charger_id: UUID
    connector_id: int
    state: Literal["active", "stopped"]
    weight: int
    started_at: AwareDatetime
    stopped_at: AwareDatetime | None


@contextmanager
def _n_scope(
    database: _Database, tenant: _Tenant, tokens: SignedTokens
) -> Iterator[psycopg.Connection[DictRow]]:
    with psycopg.connect(database.serving, row_factory=dict_row) as connection:
        membership = connection.execute(
            "SELECT * FROM control.resolve_membership(%s, %s, %s)",
            (tokens.issuer, tenant.subject, tenant.id),
        ).fetchone()
        assert membership == {
            "tenant_id": tenant.id,
            "principal_id": tenant.admin_id,
            "access_role": "admin",
        }
        connection.execute(
            "SELECT pg_catalog.set_config('app.tenant_id', %s, true)", (str(tenant.id),)
        )
        yield connection


def _read_n(connection: psycopg.Connection[DictRow], tenant: _Tenant, session: UUID) -> _SessionN:
    return _SessionN.model_validate(
        connection.execute(
            f"SELECT {_N_SESSION_COLUMNS} FROM control.sessions WHERE tenant_id = %s AND id = %s",
            (tenant.id, session),
        ).fetchone()
    )


def _billing_tables(database: _Database) -> list[str]:
    with psycopg.connect(database.bootstrap) as root:
        return [
            name
            for (name,) in root.execute(
                "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'control' "
                "AND tablename IN (%s, %s, %s) ORDER BY tablename",
                _BILLING_TABLES,
            ).fetchall()
        ]


def test_active_session_upgrade_and_rollback_proxy(
    operations_database: _Database,
    signed_tokens: SignedTokens,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    database = operations_database
    scripts = migrations._migration_files()
    assert [name for name, _, _ in scripts] == list(_SCHEMA_N_PLUS_1)
    # Limit only the initial manifest; both stages use the packaged SQL and migration ledger.
    with monkeypatch.context() as at_n:
        at_n.setattr(migrations, "_migration_files", lambda: scripts[: len(_SCHEMA_N)])
        applied_at_n = migrations.migrate(database.migration)
    assert applied_at_n == list(_SCHEMA_N)
    tables_at_n = _billing_tables(database)
    assert not tables_at_n
    tenant = _seed_tenant(database, signed_tokens, "upgrade")
    key = "operations-n-start"
    request_hash = sha256(f"start:{tenant.charger_id}:1:1".encode("ascii")).digest()
    with _n_scope(database, tenant, signed_tokens) as connection:
        active = _SessionN.model_validate(
            connection.execute(
                "INSERT INTO control.sessions "
                "(tenant_id, id, site_id, charger_id, connector_id, weight) "
                f"VALUES (%s, %s, %s, %s, 1, 1) RETURNING {_N_SESSION_COLUMNS}",
                (tenant.id, uuid4(), tenant.site_id, tenant.charger_id),
            ).fetchone()
        )
        connection.execute(
            "INSERT INTO control.session_events (tenant_id, session_id, kind, occurred_at) "
            "VALUES (%s, %s, 'started', %s)",
            (tenant.id, active.id, active.started_at),
        )
        connection.execute(
            "INSERT INTO control.session_idempotency "
            "(tenant_id, principal_id, key, request_hash, response) VALUES (%s, %s, %s, %s, %s)",
            (tenant.id, tenant.admin_id, key, request_hash, Jsonb(active.model_dump(mode="json"))),
        )
    with _n_scope(database, tenant, signed_tokens) as connection:
        assert _read_n(connection, tenant, active.id) == active
        assert active.state == "active" and active.stopped_at is None

    migration_started = perf_counter()
    applied = migrations.migrate(database.migration)
    upgrade_ms = (perf_counter() - migration_started) * 1000
    assert applied == [_BILLING_MIGRATION]

    headers = _bearer(signed_tokens, tenant.subject)
    path = tenant.path("sessions")
    expected = Session.model_validate(active.model_dump()).model_dump(mode="json")
    with _client(database, signed_tokens) as api:
        current = api.get(path, headers=headers)
        assert current.status_code == 200
        assert current.json() == {"items": [expected], "next_cursor": None}
        replay = api.post(
            path, headers=headers | {"Idempotency-Key": key}, json=_start_body(tenant)
        )
        assert replay.status_code == 201 and replay.json() == expected
        active_charge = api.post(tenant.path(f"billing/charges/{active.id}"), headers=headers)
        assert active_charge.status_code == 409 and active_charge.json() == {
            "detail": "Session is not stopped"
        }

        # Return to N-shaped SQL only. This is a compatibility probe, not a binary rollback.
        with _n_scope(database, tenant, signed_tokens) as connection:
            still_active = _read_n(connection, tenant, active.id)
            assert still_active == active
            stopped = _SessionN.model_validate(
                connection.execute(
                    "UPDATE control.sessions SET state = 'stopped', "
                    "stopped_at = GREATEST(started_at, statement_timestamp()) "
                    "WHERE tenant_id = %s AND id = %s AND state = 'active' "
                    f"RETURNING {_N_SESSION_COLUMNS}",
                    (tenant.id, active.id),
                ).fetchone()
            )
            assert stopped.stopped_at is not None and stopped.stopped_at >= active.started_at
            assert stopped == active.model_copy(
                update={"state": "stopped", "stopped_at": stopped.stopped_at}
            )
            connection.execute(
                "INSERT INTO control.session_events (tenant_id, session_id, kind, occurred_at) "
                "VALUES (%s, %s, 'stopped', %s)",
                (tenant.id, stopped.id, stopped.stopped_at),
            )

        final = api.get(path, headers=headers)
        expected_stop = Session.model_validate(stopped.model_dump()).model_dump(mode="json")
        assert final.status_code == 200
        assert final.json() == {"items": [expected_stop], "next_cursor": None}
        usage = api.get(tenant.path("billing/usage"), headers=headers)
        assert usage.status_code == 200 and usage.json() == {
            "period_start": None,
            "period_end": None,
            "starts": 1,
            "completed_sessions": 1,
        }

    retained = _billing_tables(database)
    assert retained == list(_BILLING_TABLES)
    assert migrations.migrate(database.migration) == []
    _write_report(
        tmp_path,
        "upgrade-compatibility.json",
        database,
        {
            "scope": "one synthetic session, Compose PostgreSQL and the current ASGI build",
            "schema_n": {
                "applied": applied_at_n,
                "billing_tables": tables_at_n,
                "state": active.state,
            },
            "upgrade": {"applied": applied, "migration_ms": upgrade_ms},
            "current_api": {
                "same_session_read_status": current.status_code,
                "legacy_start_replay_status": replay.status_code,
                "active_charge_status": active_charge.status_code,
                "state_after_probe": stopped.state,
                "reconciled_usage": usage.json(),
            },
            "rollback_proxy": {
                "kind": "N-column read and stop on retained N+1 schema",
                "state_before_stop": still_active.state,
                "billing_tables_retained": retained,
            },
            "binary_rollback": "not tested: no verified N-only release artifact available",
        },
    )
