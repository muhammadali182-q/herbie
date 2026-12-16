"""Rehearse a logical PostgreSQL restore on a disposable hosted Compose cluster."""

import asyncio
import json
import os
import subprocess
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import BinaryIO
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row

from herbie.domain.billing import BillingStore, InvoicePeriod
from herbie.tenancy import migrate as migrations
from herbie.tenancy.auth import Principal
from herbie.tenancy.fleet import PostgresFleet

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(
        os.environ.get("HERBIE_RUN_RESTORE_DRILL") != "1",
        reason="set HERBIE_RUN_RESTORE_DRILL=1 on a fresh restore-drill Compose project",
    ),
]

_BOOTSTRAP_DB = "herbie_restore_drill"
_BOOTSTRAP_USER = "herbie_restore_bootstrap"
_ISSUER = "https://restore-drill.test"
_SET_SCOPE = "SELECT pg_catalog.set_config('app.tenant_id', %s, true)"
_RLS_READS = {
    "sites": 1,
    "chargers": 1,
    "connectors": 1,
    "tariffs": 1,
    "sessions": 1,
    "session_events": 2,
    "session_meter_decisions": 2,
    "session_charges": 1,
    "invoices": 1,
}
_EMPTY_TABLES = ("fleet_audit", "session_idempotency", "allocations", "power_commands")
_EXPECTED_COUNTS = {
    "tenants": 2,
    "principals": 2,
    "memberships": 2,
    **{table: count * 2 for table, count in _RLS_READS.items()},
    **dict.fromkeys(_EMPTY_TABLES, 0),
}
_EXPECTED_AMOUNTS = {"session_charges": {"EUR": 44, "GBP": 62}, "invoices": {"USD": 10}}


def _compose_tool(
    project: str,
    tool: str,
    database: str,
    *options: str,
    stdin: BinaryIO | None = None,
    stdout: int | BinaryIO = subprocess.PIPE,
) -> bytes:
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--file",
            "compose.yaml",
            "--project-name",
            project,
            "exec",
            "-T",
            "postgres",
            tool,
            "--no-password",
            f"--username={_BOOTSTRAP_USER}",
            f"--dbname={database}",
            *options,
        ],
        stdin=stdin if stdin is not None else subprocess.DEVNULL,
        stdout=stdout,
        stderr=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"Container {tool} exited with code {result.returncode}"
    return result.stdout or b""


async def _seed(source: str, serving: str, tenants: tuple[UUID, UUID]) -> None:
    started = datetime(2025, 1, 1, tzinfo=UTC)
    stopped = started + timedelta(minutes=5)
    period = InvoicePeriod(period_start=started, period_end=stopped + timedelta(minutes=1))
    fleet = PostgresFleet(serving)
    for index, (tenant, currency, energy_wh) in enumerate(
        zip(tenants, ("EUR", "GBP"), (500, 1_000), strict=True), start=1
    ):
        subject = f"restore-{index}"
        name = f"Synthetic restore fleet {index}"
        principal, site, charger, tariff, session, boot = (uuid4() for _ in range(6))
        async with await psycopg.AsyncConnection.connect(source) as root, root.cursor() as cursor:
            await root.execute(
                "INSERT INTO control.tenants (tenant_id, name) VALUES (%s, %s)", (tenant, name)
            )
            await root.execute(
                "INSERT INTO control.principals (principal_id, issuer, subject) "
                "VALUES (%s, %s, %s)",
                (principal, _ISSUER, subject),
            )
            await root.execute(
                "INSERT INTO control.memberships (tenant_id, principal_id, access_role) "
                "VALUES (%s, %s, 'admin')",
                (tenant, principal),
            )
            await root.execute(
                "INSERT INTO control.sites (tenant_id, id, name, power_limit_w) "
                "VALUES (%s, %s, %s, 20000)",
                (tenant, site, name),
            )
            await root.execute(
                "INSERT INTO control.chargers (tenant_id, id, site_id, name, power_limit_w) "
                "VALUES (%s, %s, %s, %s, 7200)",
                (tenant, charger, site, name),
            )
            await root.execute(
                "INSERT INTO control.connectors "
                "(tenant_id, charger_id, connector_id, power_limit_w) "
                "VALUES (%s, %s, 1, 7200)",
                (tenant, charger),
            )
            await root.execute(
                """
                INSERT INTO control.tariffs (tenant_id, id, version, name, currency,
                                            energy_minor_per_kwh, session_fee_minor)
                VALUES (%s, %s, 1, %s, %s, 37, 25)
                """,
                (tenant, tariff, name, currency),
            )
            await root.execute(
                """
                INSERT INTO control.sessions (tenant_id, id, site_id, charger_id, connector_id,
                    state, weight, started_at, stopped_at, tariff_id, tariff_version, currency,
                    energy_minor_per_kwh, session_fee_minor)
                VALUES (%s, %s, %s, %s, 1, 'stopped', 1, %s, %s, %s, 1, %s, 37, 25)
                """,
                (tenant, session, site, charger, started, stopped, tariff, currency),
            )
            await cursor.executemany(
                "INSERT INTO control.session_events (tenant_id, session_id, kind, occurred_at) "
                "VALUES (%s, %s, %s, %s)",
                [(tenant, session, "started", started), (tenant, session, "stopped", stopped)],
            )
            await cursor.executemany(
                """
                INSERT INTO control.session_meter_decisions (tenant_id, session_id, message_id,
                    boot_id, boot_started_at, sequence, occurred_at, cumulative_energy_wh,
                    decision, delta_wh, energy_wh)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (tenant, session, uuid4(), boot, started, 1, started, 1000, "baseline", 0, 0),
                    (
                        tenant,
                        session,
                        uuid4(),
                        boot,
                        started,
                        2,
                        stopped,
                        1000 + energy_wh,
                        "advanced",
                        energy_wh,
                        energy_wh,
                    ),
                ],
            )
        identity = Principal(issuer=_ISSUER, subject=subject)
        async with fleet.transaction(identity, tenant, write=True) as tx:
            billing = BillingStore(tx)
            await billing.finalize_charge(session)
            await billing.finalize_invoice(period)


def _snapshot(
    dsn: str,
    label: str,
    manifest: list[tuple[str, str]],
    snapshots: dict[str, object],
    checks: dict[str, bool],
) -> dict[str, list[DictRow]]:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.read_only = True
        select_rows = sql.SQL(
            'SELECT * FROM {} AS t ORDER BY pg_catalog.to_jsonb(t)::text COLLATE "C"'
        )
        records = {
            table: conn.execute(select_rows.format(sql.Identifier("control", table))).fetchall()
            for table in _EXPECTED_COUNTS
        }
        history = conn.execute(
            "SELECT version, checksum, applied_at FROM herbie_migrations.schema_migrations "
            'ORDER BY version COLLATE "C"'
        ).fetchall()
    amounts: dict[str, dict[str, int]] = {}
    for table in _EXPECTED_AMOUNTS:
        totals: dict[str, int] = {}
        for row in records[table]:
            currency = row["currency"]
            totals[currency] = totals.get(currency, 0) + int(row["total_minor"])
        amounts[table] = totals
    versions_and_checksums = [(row["version"], row["checksum"]) for row in history]
    checks[f"{label}.migration_manifest"] = versions_and_checksums == manifest
    checks[f"{label}.billing_totals"] = amounts == _EXPECTED_AMOUNTS
    counts = {table: len(rows) for table, rows in records.items()}
    for table, expected in _EXPECTED_COUNTS.items():
        checks[f"{label}.count.{table}"] = counts[table] == expected
    snapshots[label] = {
        "row_counts": counts | {"schema_migrations": len(history)},
        "migration_versions": [row["version"] for row in history],
        "amounts_minor_by_currency": amounts,
    }
    return records | {"schema_migrations": history}


def _check_target_access(
    target: str, target_serving: str, tenants: tuple[UUID, UUID], checks: dict[str, bool]
) -> None:
    try:
        with psycopg.connect(target_serving):
            checks["serving_login_denied"] = False
    except psycopg.OperationalError as error:
        checks["serving_login_denied"] = "permission denied for database" in str(error)

    with psycopg.connect(target, autocommit=True) as conn:
        checks["connect_granted_only_to_database_owner"] = conn.execute(
            """
            SELECT NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_database AS d
                CROSS JOIN LATERAL pg_catalog.aclexplode(
                    COALESCE(d.datacl, pg_catalog.acldefault('d', d.datdba))
                ) AS acl
                WHERE d.datname = current_database() AND acl.grantee <> d.datdba
                  AND acl.privilege_type = 'CONNECT'
            )
            """
        ).fetchone() == (True,)
        protected = conn.execute(
            """
            SELECT c.relname FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_policy AS p ON p.polrelid = c.oid
            WHERE n.nspname = 'control' AND c.relrowsecurity AND c.relforcerowsecurity
              AND pg_catalog.pg_get_userbyid(c.relowner) = %s
              AND p.polname = 'tenant_isolation' AND p.polqual IS NOT NULL
              AND p.polwithcheck IS NOT NULL
            """,
            (migrations.MIGRATION_ROLE,),
        ).fetchall()
        expected = {*_RLS_READS, *_EMPTY_TABLES, "tenants", "memberships"}
        protected_tables = {name for (name,) in protected}
        checks["rls_enabled_forced_and_policy_present"] = protected_tables == expected

        # Assume the serving role inside the operator connection without granting CONNECT.
        with conn.transaction(force_rollback=True):
            serving = sql.Identifier(migrations.SERVING_ROLE)
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(serving))
            for index, tenant in enumerate((None, *tenants)):
                conn.execute(_SET_SCOPE, ("" if tenant is None else str(tenant),))
                for table, count in _RLS_READS.items():
                    visible = conn.execute(
                        sql.SQL("SELECT tenant_id FROM {}").format(sql.Identifier("control", table))
                    ).fetchall()
                    checks[f"rls.scope_{index}.{table}"] = visible == (
                        [] if tenant is None else [(tenant,)] * count
                    )
            first, second = tenants
            conn.execute(_SET_SCOPE, ("",))
            for label, requested, rows in (
                ("own", first, [(first, "admin")]),
                ("foreign", second, []),
            ):
                checks[f"membership.{label}"] = (
                    conn.execute(
                        "SELECT tenant_id, access_role FROM control.resolve_membership(%s, %s, %s)",
                        (_ISSUER, "restore-1", requested),
                    ).fetchall()
                    == rows
                )
            conn.execute(_SET_SCOPE, (str(first),))
            try:
                with conn.transaction(force_rollback=True):
                    conn.execute(
                        "INSERT INTO control.sites (tenant_id, id, name, power_limit_w) "
                        "VALUES (%s, %s, 'foreign restore probe', 7200)",
                        (second, uuid4()),
                    )
            except psycopg.errors.InsufficientPrivilege as error:
                checks["rls.foreign_site_insert_denied"] = "row-level security policy" in (
                    error.diag.message_primary or ""
                )
            else:
                checks["rls.foreign_site_insert_denied"] = False


def test_postgres_restore_drill(tmp_path: Path) -> None:
    output = Path(
        os.environ.get("HERBIE_RESTORE_EVIDENCE_PATH") or tmp_path / "postgres-restore-drill.json"
    )
    checks: dict[str, bool] = {}
    snapshots: dict[str, object] = {}
    started = perf_counter()
    report: dict[str, object] = {
        "started_at_utc": datetime.now(UTC).isoformat(),
        "scope": "logical restore to another database in the same disposable Compose cluster",
        "not_checked": [
            "cluster-global roles or cross-cluster restore",
            "HTTP authorization, workers, DynamoDB and archive storage",
            "AWS RDS, PITR and production RTO/RPO",
        ],
        "commit": os.environ.get("GITHUB_SHA"),
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "snapshots": snapshots,
        "checks": checks,
    }
    stage = "preflight"
    try:
        project = os.environ.get("COMPOSE_PROJECT_NAME", "")
        password = os.environ.get("POSTGRES_PASSWORD")
        assert project.startswith("herbie-postgres-restore-") and password, (
            "Use a fresh restore-drill Compose project with an explicit bootstrap password"
        )
        bootstrap = make_conninfo(
            host="127.0.0.1",
            hostaddr="127.0.0.1",
            port=5432,
            dbname=_BOOTSTRAP_DB,
            user=_BOOTSTRAP_USER,
            password=password,
            connect_timeout=5,
            options="-c statement_timeout=10000 -c lock_timeout=3000 -c timezone=UTC",
        )
        with (
            psycopg.connect(bootstrap, autocommit=True) as root,
            ExitStack() as cleanup,
            TemporaryDirectory(prefix="herbie-postgres-restore-") as temp,
        ):
            identity_sql = "SELECT system_identifier FROM pg_catalog.pg_control_system()"
            container_system_id = _compose_tool(
                project, "psql", _BOOTSTRAP_DB, "-XAtq", "-c", identity_sql
            )
            system_id = root.execute(identity_sql).fetchone()
            assert system_id and container_system_id.strip() == str(system_id[0]).encode(), (
                "The loopback connection did not match the Compose PostgreSQL cluster"
            )
            lock = root.execute(
                "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtext(%s))", (_BOOTSTRAP_DB,)
            ).fetchone()
            assert lock == (True,), "Restore drill already running on this cluster"
            existing = root.execute(
                "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname IN (%s, %s)",
                (migrations.MIGRATION_ROLE, migrations.SERVING_ROLE),
            ).fetchone()
            assert existing is None, "Refusing to touch a cluster with pre-existing tenancy roles"
            report["postgresql_server_version_num"] = root.info.server_version

            stage = "seed_source"
            suffix = uuid4().hex
            source_name, target_name = f"herbie_restore_source_{suffix}", f"herbie_restore_{suffix}"
            source_db, target_db = sql.Identifier(source_name), sql.Identifier(target_name)
            root.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(source_db))
            cleanup.callback(root.execute, sql.SQL("DROP DATABASE {}").format(source_db))
            source = make_conninfo(bootstrap, dbname=source_name)
            migrator = make_conninfo(source, user=migrations.MIGRATION_ROLE, password=token_hex(24))
            serving = make_conninfo(source, user=migrations.SERVING_ROLE, password=token_hex(24))
            manifest = [(name, checksum) for name, _, checksum in migrations._migration_files()]
            versions = [name for name, _ in manifest]
            report["expected"] = {
                "row_counts": _EXPECTED_COUNTS | {"schema_migrations": len(versions)},
                "migration_versions": versions,
                "amounts_minor_by_currency": _EXPECTED_AMOUNTS,
            }
            migrations.provision(source, migrator, serving)
            applied = migrations.migrate(migrator)
            assert applied == versions
            tenants = uuid4(), uuid4()
            asyncio.run(_seed(source, serving, tenants), loop_factory=asyncio.SelectorEventLoop)
            before = _snapshot(source, "source_before", manifest, snapshots, checks)

            stage = "backup"
            backup_at, backup_started = datetime.now(UTC), perf_counter()
            dump = Path(temp) / backup_at.strftime("postgres-%Y%m%dT%H%M%S%fZ.dump")
            with dump.open("wb") as archive:
                _compose_tool(project, "pg_dump", source_name, "--format=custom", stdout=archive)
            report["backup"] = {
                "started_at_utc": backup_at.isoformat(),
                "ended_at_utc": datetime.now(UTC).isoformat(),
                "duration_seconds": perf_counter() - backup_started,
                "size_bytes": dump.stat().st_size,
            }

            stage = "create_target"
            root.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE template0 ALLOW_CONNECTIONS false").format(
                    target_db
                )
            )
            cleanup.callback(root.execute, sql.SQL("DROP DATABASE {}").format(target_db))
            root.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(target_db))
            root.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(target_db))
            target = make_conninfo(bootstrap, dbname=target_name)

            stage = "restore"
            restore_at, restore_started = datetime.now(UTC), perf_counter()
            # Do not restore database-level ACLs or change the archived object owners/ACLs.
            with dump.open("rb") as archive:
                _compose_tool(
                    project, "pg_restore", target_name, "--single-transaction", stdin=archive
                )
            report["restore"] = {
                "started_at_utc": restore_at.isoformat(),
                "ended_at_utc": datetime.now(UTC).isoformat(),
                "duration_seconds": perf_counter() - restore_started,
            }

            stage = "reconcile"
            after = _snapshot(source, "source_after", manifest, snapshots, checks)
            restored = _snapshot(target, "restored", manifest, snapshots, checks)
            for table, rows in before.items():
                checks[f"restored.matches_source.{table}"] = restored[table] == rows
                checks[f"source_unchanged.{table}"] = after[table] == rows

            stage = "target_access"
            target_serving = make_conninfo(serving, dbname=target_name)
            _check_target_access(target, target_serving, tenants, checks)
            stage = "cleanup"
        report["temporary_databases_and_dump_removed"] = True
        stage = "complete"
    except (psycopg.Error, migrations.MigrationError) as error:
        # Provisioning diagnostics can include SQL with passwords.
        raise AssertionError(f"Restore drill {stage} failed: {type(error).__name__}") from None
    finally:
        mismatches = [check for check, passed in checks.items() if not passed]
        report.update(
            status="passed" if stage == "complete" and not mismatches else "failed",
            stage=stage,
            ended_at_utc=datetime.now(UTC).isoformat(),
            duration_seconds=perf_counter() - started,
            checks_completed=len(checks),
            mismatch_count=len(mismatches) if checks else None,
            mismatches=mismatches,
        )
        output.write_text(f"{json.dumps(report, indent=2)}\n", encoding="utf-8")
    assert not mismatches, mismatches
