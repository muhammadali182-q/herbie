"""Control-plane fleet contracts and PostgreSQL tenant transactions."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Literal, Self
from uuid import UUID

from psycopg import AsyncConnection, IsolationLevel, sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import DictRow, dict_row
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from herbie.tenancy.auth import Principal

type Resource = Literal["sites", "chargers", "tariffs"]

type PowerWatts = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
type MoneyMinor = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]

_SET_TENANT = "SELECT pg_catalog.set_config('app.tenant_id', %s, true)"


class FleetInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class FleetRecord(FleetInput):
    id: UUID
    name: str = Field(min_length=1, max_length=120)


class Site(FleetRecord):
    power_limit_w: int = Field(strict=True, ge=1, le=100_000_000)
    maintenance_start: AwareDatetime | None = None
    maintenance_end: AwareDatetime | None = None
    offline_alert_after_s: int | None = Field(default=None, strict=True, ge=1, le=604_800)

    @model_validator(mode="after")
    def validate_maintenance(self) -> Self:
        start, end = self.maintenance_start, self.maintenance_end
        if (start is None) != (end is None) or (
            start is not None and end is not None and end <= start
        ):
            raise ValueError("maintenance requires a start and a later end")
        return self


class Connector(FleetInput):
    id: int = Field(strict=True, ge=1, le=64)
    power_limit_w: PowerWatts


class Charger(FleetRecord):
    site_id: UUID
    power_limit_w: PowerWatts
    connectors: list[Connector] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_connectors(self) -> Self:
        if len({connector.id for connector in self.connectors}) != len(self.connectors):
            raise ValueError("connector IDs must be unique within a charger")
        return self


class TariffInput(FleetRecord):
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    energy_minor_per_kwh: MoneyMinor
    session_fee_minor: MoneyMinor = 0


class Tariff(TariffInput):
    version: int


class MembershipRequiredError(Exception):
    """No active membership matching the verified identity and requested tenant."""


class AdminRequiredError(Exception):
    """An active member lacks permission to make fleet changes."""


class InvalidCursorError(ValueError):
    """The cursor is not valid in the selected tenant and endpoint."""


class FleetConflictError(Exception):
    """The requested configuration conflicts with the fleet or its power reservations."""


class PostgresFleet:
    def __init__(self, dsn: str) -> None:
        if conninfo_to_dict(dsn).get("user") != "herbie_api":
            raise ValueError("the API database URL must use the herbie_api serving login")
        self._dsn = dsn

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[AsyncConnection[DictRow]]:
        async with await AsyncConnection.connect(
            self._dsn, row_factory=dict_row, connect_timeout=5
        ) as connection:
            # Reads after waiting on a lock must see the last committed decision.
            await connection.set_isolation_level(IsolationLevel.READ_COMMITTED)
            yield connection

    async def check_ready(self) -> None:
        """Verify that PostgreSQL accepts connections and answers a trivial query."""
        async with self._connection() as connection:
            await connection.execute("SELECT 1")

    @asynccontextmanager
    async def transaction(
        self, principal: Principal, requested_tenant: UUID, *, write: bool = False
    ) -> AsyncIterator["FleetTransaction"]:
        async with self._connection() as connection:
            membership = await (
                await connection.execute(
                    "SELECT * FROM control.resolve_membership(%s, %s, %s)",
                    (principal.issuer, principal.subject, requested_tenant),
                )
            ).fetchone()
            if membership is None:
                raise MembershipRequiredError
            if write and membership["access_role"] != "admin":
                raise AdminRequiredError
            tenant_id: UUID = membership["tenant_id"]
            await connection.execute(_SET_TENANT, (str(tenant_id),))
            yield FleetTransaction(connection, tenant_id, membership["principal_id"])

    @asynccontextmanager
    async def service_transaction(self, tenant_id: UUID) -> AsyncIterator["FleetTransaction"]:
        """Worker only: require trusted static scope and exact broker ACLs before use."""
        async with self._connection() as connection:
            await connection.execute(_SET_TENANT, (str(tenant_id),))
            yield FleetTransaction(connection, tenant_id, principal_id=None)


class FleetTransaction:
    def __init__(
        self, connection: AsyncConnection[DictRow], tenant_id: UUID, principal_id: UUID | None
    ) -> None:
        self.connection = connection
        self.tenant_id = tenant_id
        self.principal_id = principal_id

    async def rows(
        self, query: str | sql.SQL | sql.Composed, params: Sequence[object]
    ) -> list[DictRow]:
        return await (await self.connection.execute(query, params)).fetchall()

    async def lock_charger(self, charger_id: UUID) -> UUID | None:
        """Serialize changes to charger identity before taking any site locks."""
        await self.connection.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(1, pg_catalog.hashtext(%s))",
            (f"{self.tenant_id}:{charger_id}",),
        )
        rows = await self.rows(
            "SELECT site_id FROM control.chargers WHERE tenant_id = %s AND id = %s",
            (self.tenant_id, charger_id),
        )
        site_id: UUID | None = rows[0]["site_id"] if rows else None
        return site_id

    async def lock_site(self, site_id: UUID) -> int | None:
        rows = await self.rows(
            "SELECT power_limit_w FROM control.sites "
            "WHERE tenant_id = %s AND id = %s FOR NO KEY UPDATE",
            (self.tenant_id, site_id),
        )
        limit_w: int | None = rows[0]["power_limit_w"] if rows else None
        return limit_w

    async def _page_rows(
        self, resource: Resource, offset: UUID | None, count: int
    ) -> list[DictRow]:
        table = sql.Identifier("control", resource)
        if offset is not None and not await self.rows(
            sql.SQL("SELECT 1 FROM {} WHERE tenant_id = %s AND id = %s LIMIT 1").format(table),
            (self.tenant_id, offset),
        ):
            raise InvalidCursorError
        projection, order = (
            ("DISTINCT ON (id) *", "id, version DESC") if resource == "tariffs" else ("*", "id")
        )
        rows = await self.rows(
            sql.SQL(
                "SELECT {} FROM {} WHERE tenant_id = %s AND (%s::uuid IS NULL OR id > %s) "
                "ORDER BY {} LIMIT %s"
            ).format(sql.SQL(projection), table, sql.SQL(order)),
            (self.tenant_id, offset, offset, count),
        )
        for row in rows:
            del row["tenant_id"]
        return rows

    async def _chargers(self, rows: list[DictRow]) -> list[Charger]:
        if not rows:
            return []
        connectors = await self.rows(
            "SELECT charger_id, connector_id AS id, power_limit_w FROM control.connectors "
            "WHERE tenant_id = %s AND charger_id = ANY(%s) ORDER BY connector_id",
            (self.tenant_id, [row["id"] for row in rows]),
        )
        groups: dict[UUID, list[DictRow]] = {row["id"]: [] for row in rows}
        for connector in connectors:
            groups[connector.pop("charger_id")].append(connector)
        return [Charger.model_validate({**row, "connectors": groups[row["id"]]}) for row in rows]

    async def sites(self, after: UUID | None, count: int) -> list[Site]:
        return [Site.model_validate(row) for row in await self._page_rows("sites", after, count)]

    async def chargers(self, after: UUID | None, count: int) -> list[Charger]:
        return await self._chargers(await self._page_rows("chargers", after, count))

    async def tariffs(self, after: UUID | None, count: int) -> list[Tariff]:
        return [
            Tariff.model_validate(row) for row in await self._page_rows("tariffs", after, count)
        ]

    async def charger(self, charger_id: UUID) -> Charger | None:
        rows = await self.rows(
            "SELECT id, site_id, name, power_limit_w FROM control.chargers "
            "WHERE tenant_id = %s AND id = %s",
            (self.tenant_id, charger_id),
        )
        chargers = await self._chargers(rows)
        return chargers[0] if chargers else None

    async def _audit(self, resource: Resource, resource_id: UUID) -> None:
        await self.connection.execute(
            "INSERT INTO control.fleet_audit (tenant_id, principal_id, resource, resource_id) "
            "VALUES (%s, %s, %s, %s)",
            (self.tenant_id, self.principal_id, resource, resource_id),
        )

    async def save_site(self, site: Site) -> Site:
        # The upsert holds the site lock through this reservation check and commit.
        await self.connection.execute(
            """
            INSERT INTO control.sites (tenant_id, id, name, power_limit_w, maintenance_start,
                                       maintenance_end, offline_alert_after_s)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, id) DO UPDATE SET name = EXCLUDED.name,
                power_limit_w = EXCLUDED.power_limit_w,
                maintenance_start = EXCLUDED.maintenance_start,
                maintenance_end = EXCLUDED.maintenance_end,
                offline_alert_after_s = EXCLUDED.offline_alert_after_s
            """,
            (
                self.tenant_id,
                site.id,
                site.name,
                site.power_limit_w,
                site.maintenance_start,
                site.maintenance_end,
                site.offline_alert_after_s,
            ),
        )
        rows = await self.rows(
            """
            SELECT COALESCE(SUM(GREATEST(a.applied_w, a.target_w)), 0) AS reserved_w
            FROM control.chargers AS c
            JOIN control.allocations AS a ON a.tenant_id = c.tenant_id AND a.charger_id = c.id
            WHERE c.tenant_id = %s AND c.site_id = %s
            """,
            (self.tenant_id, site.id),
        )
        if rows[0]["reserved_w"] > site.power_limit_w:
            raise FleetConflictError
        await self._audit("sites", site.id)
        return site

    async def save_charger(self, charger: Charger) -> Charger:
        previous_site = await self.lock_charger(charger.id)
        sites = {charger.site_id}
        if previous_site is not None:
            sites.add(previous_site)
        for site_id in sorted(sites):
            if await self.lock_site(site_id) is None:
                raise FleetConflictError
        if previous_site is not None:
            rows = await self.rows(
                """
                SELECT connector_id, GREATEST(applied_w, target_w) AS reserved_w,
                       version <> applied_version AS outstanding
                FROM control.allocations WHERE tenant_id = %s AND charger_id = %s
                """,
                (self.tenant_id, charger.id),
            )
            reservations: dict[int, int] = {row["connector_id"]: row["reserved_w"] for row in rows}
            if sum(reservations.values()) > charger.power_limit_w or any(
                reservations.get(entry.id, 0) > entry.power_limit_w for entry in charger.connectors
            ):
                raise FleetConflictError
            if previous_site != charger.site_id and (
                any(row["reserved_w"] or row["outstanding"] for row in rows)
                or await self.rows(
                    "SELECT 1 FROM control.sessions "
                    "WHERE tenant_id = %s AND charger_id = %s AND state = 'active' LIMIT 1",
                    (self.tenant_id, charger.id),
                )
            ):
                raise FleetConflictError
        await self.connection.execute(
            """
            INSERT INTO control.chargers (tenant_id, id, site_id, name, power_limit_w)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, id) DO UPDATE SET site_id = EXCLUDED.site_id,
                name = EXCLUDED.name, power_limit_w = EXCLUDED.power_limit_w
            """,
            (self.tenant_id, charger.id, charger.site_id, charger.name, charger.power_limit_w),
        )
        async with self.connection.cursor() as cursor:
            await cursor.executemany(
                """
                INSERT INTO control.connectors (tenant_id, charger_id, connector_id, power_limit_w)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (tenant_id, charger_id, connector_id)
                DO UPDATE SET power_limit_w = EXCLUDED.power_limit_w
                """,
                [
                    (self.tenant_id, charger.id, entry.id, entry.power_limit_w)
                    for entry in charger.connectors
                ],
            )
        await self._audit("chargers", charger.id)
        return (await self._chargers([charger.model_dump(exclude={"connectors"})]))[0]

    async def append_tariff(self, tariff: TariffInput) -> Tariff:
        rows = await self.rows(
            """
            INSERT INTO control.tariffs (tenant_id, id, version, name, currency,
                                         energy_minor_per_kwh, session_fee_minor)
            SELECT %s, %s, COALESCE(MAX(version), 0) + 1, %s, %s, %s, %s
            FROM control.tariffs WHERE tenant_id = %s AND id = %s
            RETURNING version
            """,
            (
                self.tenant_id,
                tariff.id,
                tariff.name,
                tariff.currency,
                tariff.energy_minor_per_kwh,
                tariff.session_fee_minor,
                self.tenant_id,
                tariff.id,
            ),
        )
        await self._audit("tariffs", tariff.id)
        return Tariff(**tariff.model_dump(), version=rows[0]["version"])
