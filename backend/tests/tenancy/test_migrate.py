"""Unit tests for the migration transaction and CLI, without PostgreSQL."""

import hashlib
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Self

import psycopg
import pytest
from psycopg import sql

from herbie.tenancy import migrate as cli

_DB = 'herbie"test'
_ENDPOINT = "localhost:5432/herbie%22test"
_BOOTSTRAP_DSN = f"postgresql://pg_bootstrap:bootstrap-test@{_ENDPOINT}"
_MIGRATION_DSN = f"postgresql://herbie_migrator:migrate%27test@{_ENDPOINT}"
_SERVING_DSN = f"postgresql://herbie_api:serve%27test@{_ENDPOINT}"

type _Params = tuple[str | int, ...]


@dataclass
class _Result:
    rows: list[tuple[object, ...]] = field(default_factory=list)

    def fetchone(self) -> tuple[object, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class _FakeDatabase:
    def __init__(self) -> None:
        self.roles: dict[str, bool] = {cli.MIGRATION_ROLE: True}
        self.session = (cli.MIGRATION_ROLE, cli.MIGRATION_ROLE, _DB)
        self.bootstrap_ok = True
        self.history_owned = True
        self.history: dict[str, str] = {}
        self.connections: list[str] = []
        self.statements: list[tuple[str | bytes, _Params]] = []
        self.fail_script: bytes | None = None
        self.commits = 0
        self.rollbacks = 0

    @contextmanager
    def connect(self, dsn: str) -> Iterator[Self]:
        self.connections.append(dsn)
        previous_history = self.history.copy()
        try:
            yield self
        except Exception:
            self.history = previous_history
            self.rollbacks += 1
            raise
        else:
            self.commits += 1

    def execute(
        self,
        statement: str | bytes | sql.Composable,
        params: _Params = (),
        *,
        prepare: bool | None = None,
    ) -> _Result:
        if isinstance(statement, sql.Composable):
            statement = statement.as_string()
        self.statements.append((statement, params))
        if isinstance(statement, bytes):
            assert prepare is False
            if statement == self.fail_script:
                raise psycopg.errors.SyntaxError("fake DDL failure")
        elif "pg_catalog.pg_auth_members" in statement:
            role = str(params[-1])
            return _Result([(self.roles[role],)] if role in self.roles else [])
        elif "SELECT rolsuper AND" in statement:
            return _Result([(self.bootstrap_ok,)])
        elif statement.startswith("SELECT current_user, session_user"):
            return _Result([self.session])
        elif "SELECT n.nspowner" in statement:
            return _Result([(self.history_owned,)])
        elif statement.startswith("SELECT version, checksum"):
            return _Result(sorted(self.history.items()))
        elif statement.startswith("INSERT INTO herbie_migrations.schema_migrations"):
            version, checksum = params
            assert isinstance(version, str) and isinstance(checksum, str)
            assert version not in self.history
            self.history[version] = checksum
        return _Result()

    def scripts_executed(self) -> list[bytes]:
        return [statement for statement, _ in self.statements if isinstance(statement, bytes)]


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> _FakeDatabase:
    fake = _FakeDatabase()
    monkeypatch.setattr(psycopg, "connect", fake.connect)
    return fake


@pytest.fixture
def script_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "tenancy" / "migrations"
    directory.mkdir(parents=True)
    monkeypatch.setattr(cli, "files", lambda _: tmp_path)
    return directory


MIGRATION_NAMES = ["0001_control.sql", "0002_sessions_and_power.sql", "0003_billing.sql"]


def test_bundled_migration_is_recorded_under_lock_and_not_replayed(database: _FakeDatabase) -> None:
    directory = files("herbie").joinpath("tenancy", "migrations")
    scripts = [directory.joinpath(name).read_bytes() for name in MIGRATION_NAMES]

    assert cli.migrate(_MIGRATION_DSN) == MIGRATION_NAMES
    assert cli.migrate(_MIGRATION_DSN) == []

    assert database.history == {
        name: hashlib.sha256(script).hexdigest()
        for name, script in zip(MIGRATION_NAMES, scripts, strict=True)
    }
    assert database.scripts_executed() == scripts
    assert database.commits == 2
    lock = next(i for i, (query, _) in enumerate(database.statements) if "advisory" in str(query))
    ddl = next(
        i for i, (query, _) in enumerate(database.statements) if "CREATE SCHEMA" in str(query)
    )
    assert lock < ddl


def test_pending_migrations_run_in_order_and_roll_back_as_a_batch(
    database: _FakeDatabase, script_directory: Path
) -> None:
    first = b"SELECT 1; SELECT 2;"
    second = b"SELECT 3;"
    script_directory.joinpath("0002_second.sql").write_bytes(second)
    script_directory.joinpath("0001_first.sql").write_bytes(first)
    script_directory.joinpath("notes.txt").touch()
    script_directory.joinpath("0003_is_a_directory.sql").mkdir()
    database.fail_script = second

    with pytest.raises(psycopg.errors.SyntaxError):
        cli.migrate(_MIGRATION_DSN)

    assert database.scripts_executed() == [first, second]
    assert database.history == {}
    assert database.rollbacks == 1

    database.fail_script = None
    assert cli.migrate(_MIGRATION_DSN) == ["0001_first.sql", "0002_second.sql"]


@pytest.mark.parametrize(
    ("version", "error"),
    [("0001_first.sql", "checksum mismatch"), ("0002_second.sql", "packaged order")],
)
def test_migration_rejects_changed_or_out_of_order_history(
    database: _FakeDatabase, script_directory: Path, version: str, error: str
) -> None:
    script_directory.joinpath("0001_first.sql").write_bytes(b"SELECT 1;")
    script_directory.joinpath("0002_second.sql").write_bytes(b"SELECT 2;")
    database.history[version] = "incorrect checksum"

    with pytest.raises(cli.MigrationError, match=error):
        cli.migrate(_MIGRATION_DSN)

    assert not database.scripts_executed()
    assert database.rollbacks == 1


def test_migration_rejects_empty_package(database: _FakeDatabase, script_directory: Path) -> None:
    with pytest.raises(cli.MigrationError, match="no bundled SQL migrations"):
        cli.migrate(_MIGRATION_DSN)
    assert not database.connections


@pytest.mark.parametrize("dsn", [_SERVING_DSN, _MIGRATION_DSN.rsplit("/", 1)[0]])
def test_migration_requires_explicit_migrator_and_database(
    database: _FakeDatabase, dsn: str
) -> None:
    with pytest.raises(cli.MigrationError, match="explicit database and the herbie_migrator login"):
        cli.migrate(dsn)
    assert not database.connections


@pytest.mark.parametrize(
    ("problem", "error"),
    [("session", "must connect as"), ("role", "unsafe privileges"), ("history", "must be a table")],
)
def test_migration_rejects_unsafe_session_or_history(
    database: _FakeDatabase, problem: str, error: str
) -> None:
    if problem == "session":
        database.session = (cli.MIGRATION_ROLE, "pg_bootstrap", _DB)
    elif problem == "role":
        database.roles[cli.MIGRATION_ROLE] = False
    else:
        database.history_owned = False

    with pytest.raises(cli.MigrationError, match=error):
        cli.migrate(_MIGRATION_DSN)

    assert not database.scripts_executed()
    assert database.rollbacks == 1


@pytest.mark.parametrize("existing_roles", [True, False])
def test_provision_uses_quoted_roles_passwords_and_database(
    database: _FakeDatabase, existing_roles: bool
) -> None:
    database.roles = (
        dict.fromkeys((cli.MIGRATION_ROLE, cli.SERVING_ROLE), True) if existing_roles else {}
    )

    cli.provision(_BOOTSTRAP_DSN, _MIGRATION_DSN, _SERVING_DSN)

    assert database.connections == [_BOOTSTRAP_DSN]
    command = "ALTER" if existing_roles else "CREATE"
    statements = [query for query, _ in database.statements if isinstance(query, str)]
    role_statements = [query for query in statements if query.startswith(f"{command} ROLE")]
    flags = "LOGIN NOSUPERUSER NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
    assert role_statements == [
        f"{command} ROLE \"herbie_migrator\" WITH {flags} PASSWORD 'migrate''test'",
        f"{command} ROLE \"herbie_api\" WITH {flags} PASSWORD 'serve''test'",
    ]
    assert 'GRANT CONNECT ON DATABASE "herbie""test" TO "herbie_api"' in statements
    assert 'GRANT CONNECT, CREATE ON DATABASE "herbie""test" TO "herbie_migrator"' in statements
    assert database.commits == 1


@pytest.mark.parametrize(
    ("bootstrap", "migration", "serving", "error"),
    [
        (f"postgresql://{_ENDPOINT}", _MIGRATION_DSN, _SERVING_DSN, "separate bootstrap"),
        (_MIGRATION_DSN, _MIGRATION_DSN, _SERVING_DSN, "separate bootstrap"),
        (_BOOTSTRAP_DSN, _SERVING_DSN, _SERVING_DSN, "requires herbie_migrator"),
        (_BOOTSTRAP_DSN, _MIGRATION_DSN, _MIGRATION_DSN, "requires herbie_migrator"),
        (
            _BOOTSTRAP_DSN.rsplit("/", 1)[0],
            _MIGRATION_DSN,
            _SERVING_DSN,
            "same explicit database",
        ),
        (
            _BOOTSTRAP_DSN,
            _MIGRATION_DSN,
            _SERVING_DSN.replace("localhost", "other-host"),
            "same explicit database",
        ),
        (
            _BOOTSTRAP_DSN,
            _MIGRATION_DSN,
            _SERVING_DSN.replace("serve%27test", "migrate%27test"),
            "distinct, nonempty passwords",
        ),
        (
            _BOOTSTRAP_DSN,
            _MIGRATION_DSN,
            f"postgresql://herbie_api@{_ENDPOINT}",
            "distinct, nonempty passwords",
        ),
    ],
)
def test_provision_rejects_invalid_configuration_before_connecting(
    database: _FakeDatabase, bootstrap: str, migration: str, serving: str, error: str
) -> None:
    with pytest.raises(cli.MigrationError, match=error):
        cli.provision(bootstrap, migration, serving)
    assert not database.connections


@pytest.mark.parametrize("bootstrap_ok", [True, False])
def test_provision_rejects_non_bootstrap_sessions_or_privileged_roles(
    database: _FakeDatabase, bootstrap_ok: bool
) -> None:
    database.bootstrap_ok = bootstrap_ok
    database.roles[cli.SERVING_ROLE] = False
    expected = "unsafe privileges" if bootstrap_ok else "bootstrap superuser"

    with pytest.raises(cli.MigrationError, match=expected):
        cli.provision(_BOOTSTRAP_DSN, _MIGRATION_DSN, _SERVING_DSN)

    assert database.rollbacks == 1


@pytest.fixture(autouse=True)
def clear_database_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HERBIE_BOOTSTRAP_DATABASE_URL", raising=False)
    monkeypatch.delenv("HERBIE_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("HERBIE_DATABASE_URL", raising=False)


def test_migration_cli_only_requires_migration_dsn(
    database: _FakeDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HERBIE_MIGRATION_DATABASE_URL", _MIGRATION_DSN)

    assert cli.main([]) == 0
    assert cli.main([]) == 0

    assert database.connections == [_MIGRATION_DSN, _MIGRATION_DSN]
    assert capsys.readouterr().out.splitlines() == [
        "Applied migrations: " + ", ".join(MIGRATION_NAMES),
        "No pending migrations.",
    ]


def test_provision_cli_uses_three_environment_urls_then_migrates(
    database: _FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERBIE_BOOTSTRAP_DATABASE_URL", _BOOTSTRAP_DSN)
    monkeypatch.setenv("HERBIE_MIGRATION_DATABASE_URL", _MIGRATION_DSN)
    monkeypatch.setenv("HERBIE_DATABASE_URL", _SERVING_DSN)

    assert cli.main(["--provision"]) == 0

    assert database.connections == [_BOOTSTRAP_DSN, _MIGRATION_DSN]
    assert list(database.history) == MIGRATION_NAMES


def test_run_exits_with_missing_configuration_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["herbie-db-migrate", "--provision"])
    monkeypatch.setenv("HERBIE_BOOTSTRAP_DATABASE_URL", "   ")

    with pytest.raises(SystemExit) as error:
        cli.run()

    assert error.value.code == 2
    assert capsys.readouterr().err.strip() == (
        "missing required environment: HERBIE_BOOTSTRAP_DATABASE_URL, "
        "HERBIE_MIGRATION_DATABASE_URL, HERBIE_DATABASE_URL"
    )


@pytest.mark.parametrize(
    "dsn", ["bad-option=do-not-print", _MIGRATION_DSN.replace("migrate%27test", "%FF")]
)
def test_cli_reports_invalid_dsn_without_leaking_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dsn: str
) -> None:
    monkeypatch.setenv("HERBIE_MIGRATION_DATABASE_URL", dsn)

    assert cli.main([]) == 1

    assert capsys.readouterr().err.strip() == "migration failed: invalid database connection string"


def test_cli_does_not_expose_driver_diagnostics(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail_connect(dsn: str) -> None:
        raise psycopg.OperationalError(f"error connecting with {dsn}")

    monkeypatch.setenv("HERBIE_MIGRATION_DATABASE_URL", _MIGRATION_DSN)
    monkeypatch.setattr(psycopg, "connect", fail_connect)

    assert cli.main([]) == 1

    assert capsys.readouterr().err.strip() == "migration failed (OperationalError)"
