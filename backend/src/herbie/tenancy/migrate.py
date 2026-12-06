"""Provision database logins and apply the bundled PostgreSQL migrations."""

import argparse
import hashlib
import os
import sys
from collections.abc import Sequence
from importlib.resources import files
from typing import cast

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import TupleRow

SERVING_ROLE = "herbie_api"
MIGRATION_ROLE = "herbie_migrator"

_BOOTSTRAP_ENV = "HERBIE_BOOTSTRAP_DATABASE_URL"
_MIGRATION_ENV = "HERBIE_MIGRATION_DATABASE_URL"
_SERVING_ENV = "HERBIE_DATABASE_URL"
_LOCK_KEY = 0x4845524249450001


class MigrationError(RuntimeError):
    """An invalid configuration or database migration state."""


def _dsn_info(dsn: str) -> dict[str, str]:
    try:
        # Parsed conninfo values are strings when no keyword overrides are passed.
        return cast(dict[str, str], conninfo_to_dict(dsn))
    except (psycopg.ProgrammingError, UnicodeError):
        raise MigrationError("invalid database connection string") from None


def _lock_database(conn: psycopg.Connection[TupleRow]) -> None:
    # Check history against the latest committed state after acquiring the lock.
    conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    conn.execute("SET LOCAL search_path = pg_catalog, pg_temp")
    conn.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (_LOCK_KEY,))


def _check_role(conn: psycopg.Connection[TupleRow], role: str) -> bool:
    """Return whether the role exists, refusing pre-existing privileged roles."""
    row = conn.execute(
        """
        SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole
                                    OR rolreplication OR rolbypassrls)
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_auth_members
                WHERE member = r.oid OR roleid = r.oid
            )
            AND (rolname <> %s OR NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_shdepend
                WHERE refclassid = 'pg_catalog.pg_authid'::regclass
                    AND refobjid = r.oid AND deptype = 'o'
            ))
        FROM pg_catalog.pg_roles AS r WHERE rolname = %s
        """,
        (SERVING_ROLE, role),
    ).fetchone()
    if row is None:
        return False
    if row != (True,):
        raise MigrationError(f"{role} has unsafe privileges, memberships, or ownership")
    return True


def provision(bootstrap_dsn: str, migration_dsn: str, serving_dsn: str) -> None:
    """Create or refresh the two logins in an existing disposable database."""
    bootstrap, migration, serving = map(_dsn_info, (bootstrap_dsn, migration_dsn, serving_dsn))
    bootstrap_user = bootstrap.get("user")
    database = bootstrap.get("dbname")
    if not bootstrap_user or bootstrap_user in (MIGRATION_ROLE, SERVING_ROLE):
        raise MigrationError("provisioning requires a separate bootstrap login")
    if migration.get("user") != MIGRATION_ROLE or serving.get("user") != SERVING_ROLE:
        raise MigrationError(f"provisioning requires {MIGRATION_ROLE} and {SERVING_ROLE} logins")
    if not database or any(
        info.get(key) != bootstrap.get(key)
        for info in (migration, serving)
        for key in ("dbname", "host", "hostaddr", "port", "service")
    ):
        raise MigrationError("provisioning URLs must use the same explicit database and endpoint")
    passwords = {info.get("password") for info in (bootstrap, migration, serving)}
    if len(passwords) != 3 or not all(passwords):
        raise MigrationError("provisioning requires three distinct, nonempty passwords")

    with psycopg.connect(bootstrap_dsn) as conn:
        _lock_database(conn)
        bootstrap_ok = conn.execute(
            """
            SELECT rolsuper AND current_user = %s AND session_user = %s
                AND current_database() = %s
            FROM pg_catalog.pg_roles WHERE rolname = current_user
            """,
            (bootstrap_user, bootstrap_user, database),
        ).fetchone()
        if bootstrap_ok != (True,):
            raise MigrationError("provisioning must connect as the database bootstrap superuser")

        conn.execute("SET LOCAL password_encryption = 'scram-sha-256'")
        for role, info in ((MIGRATION_ROLE, migration), (SERVING_ROLE, serving)):
            command = sql.SQL("ALTER ROLE") if _check_role(conn, role) else sql.SQL("CREATE ROLE")
            conn.execute(
                sql.SQL(
                    "{} {} WITH LOGIN NOSUPERUSER NOINHERIT NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(command, sql.Identifier(role), sql.Literal(info["password"]))
            )
        db = sql.Identifier(database)
        api = sql.Identifier(SERVING_ROLE)
        migrator = sql.Identifier(MIGRATION_ROLE)
        conn.execute(
            sql.SQL("REVOKE CREATE, TEMPORARY ON DATABASE {} FROM PUBLIC, {}").format(db, api)
        )
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db, api))
        conn.execute(sql.SQL("GRANT CONNECT, CREATE ON DATABASE {} TO {}").format(db, migrator))


def _migration_files() -> list[tuple[str, bytes, str]]:
    directory = files("herbie").joinpath("tenancy", "migrations")
    scripts = []
    for entry in sorted(directory.iterdir(), key=lambda item: item.name):
        if entry.name.endswith(".sql") and entry.is_file():
            contents = entry.read_bytes()
            scripts.append((entry.name, contents, hashlib.sha256(contents).hexdigest()))
    if not scripts:
        raise MigrationError("no bundled SQL migrations found")
    return scripts


def migrate(migration_dsn: str) -> list[str]:
    """Apply pending SQL migrations atomically and return their file names."""
    info = _dsn_info(migration_dsn)
    database = info.get("dbname")
    if info.get("user") != MIGRATION_ROLE or not database:
        raise MigrationError(
            f"migrations require an explicit database and the {MIGRATION_ROLE} login"
        )
    scripts = _migration_files()
    applied = []
    with psycopg.connect(migration_dsn) as conn:
        _lock_database(conn)
        session = conn.execute("SELECT current_user, session_user, current_database()").fetchone()
        expected_session = (MIGRATION_ROLE, MIGRATION_ROLE, database)
        if session != expected_session or not _check_role(conn, MIGRATION_ROLE):
            raise MigrationError(f"migrations must connect as {MIGRATION_ROLE} to the target DB")

        conn.execute(
            """
            CREATE SCHEMA IF NOT EXISTS herbie_migrations AUTHORIZATION herbie_migrator;
            REVOKE ALL ON SCHEMA herbie_migrations FROM PUBLIC, herbie_api;
            CREATE TABLE IF NOT EXISTS herbie_migrations.schema_migrations (
                version text PRIMARY KEY,
                checksum text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            );
            REVOKE ALL ON TABLE herbie_migrations.schema_migrations FROM PUBLIC, herbie_api;
            """,
            prepare=False,
        )
        owned = conn.execute(
            """
            SELECT n.nspowner = r.oid AND c.relowner = r.oid AND c.relkind = 'r'
            FROM pg_catalog.pg_namespace AS n
            JOIN pg_catalog.pg_class AS c ON c.relnamespace = n.oid
            JOIN pg_catalog.pg_roles AS r ON r.rolname = current_user
            WHERE n.nspname = 'herbie_migrations' AND c.relname = 'schema_migrations'
            """
        ).fetchone()
        if owned != (True,):
            raise MigrationError("migration history must be a table in a migrator-owned schema")

        history = conn.execute(
            "SELECT version, checksum FROM herbie_migrations.schema_migrations "
            'ORDER BY version COLLATE "C"'
        ).fetchall()
        if [row[0] for row in history] != [script[0] for script in scripts[: len(history)]]:
            raise MigrationError("database migration history does not match the packaged order")
        for (version, checksum), (_, _, expected) in zip(history, scripts, strict=False):
            if checksum != expected:
                raise MigrationError(f"migration checksum mismatch: {version}")

        for name, contents, checksum in scripts[len(history) :]:
            conn.execute(contents, prepare=False)
            conn.execute(
                "INSERT INTO herbie_migrations.schema_migrations (version, checksum) "
                "VALUES (%s, %s)",
                (name, checksum),
            )
            applied.append(name)
    return applied


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply H.E.R.B.I.E. PostgreSQL migrations")
    parser.add_argument("--provision", action="store_true", help="Provision logins first")
    args = parser.parse_args(arguments)

    required = (
        (_BOOTSTRAP_ENV, _MIGRATION_ENV, _SERVING_ENV) if args.provision else (_MIGRATION_ENV,)
    )
    dsns = {name: os.environ.get(name, "") for name in required}
    missing = [name for name, dsn in dsns.items() if not dsn.strip()]
    if missing:
        print(f"missing required environment: {', '.join(missing)}", file=sys.stderr)
        return 2

    stage = "provisioning" if args.provision else "migration"
    try:
        if args.provision:
            provision(dsns[_BOOTSTRAP_ENV], dsns[_MIGRATION_ENV], dsns[_SERVING_ENV])
            stage = "migration"
        applied = migrate(dsns[_MIGRATION_ENV])
    except MigrationError as error:
        print(f"{stage} failed: {error}", file=sys.stderr)
        return 1
    except (psycopg.Error, OSError) as error:
        # Driver diagnostics can include connection strings or provisioning SQL.
        print(f"{stage} failed ({type(error).__name__})", file=sys.stderr)
        return 1

    print(f"Applied migrations: {', '.join(applied)}" if applied else "No pending migrations.")
    return 0


def run() -> None:
    raise SystemExit(main())


if __name__ == "__main__":  # pragma: no cover - module execution guard
    run()
