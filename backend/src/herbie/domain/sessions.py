"""PostgreSQL session transitions, allocations, and the durable power outbox."""

from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from herbie.domain.billing import lock_billing_periods
from herbie.domain.power import ConnectorKey, ConnectorPower, plan_commands
from herbie.tenancy.fleet import AdminRequiredError, FleetTransaction, InvalidCursorError

type ConnectorNumber = Annotated[int, Field(strict=True, ge=1, le=64)]
type CommandWatts = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
type CommandVersion = Annotated[int, Field(strict=True, gt=0, lt=2**63)]

_SESSION_FIELDS = (
    "id, site_id, charger_id, connector_id, state, weight, started_at, stopped_at, "
    "tariff_id, tariff_version, currency, energy_minor_per_kwh, session_fee_minor"
)


class SessionNotFoundError(Exception):
    """The requested connector, session, or tariff is absent from the authorized fleet."""


class SessionConflictError(Exception):
    """The requested transition conflicts with an earlier request or current state."""


class StartSession(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    charger_id: UUID
    connector_id: ConnectorNumber
    weight: int = Field(strict=True, gt=0, lt=2**31)
    tariff_id: UUID | None = None


class Session(BaseModel):
    id: UUID
    site_id: UUID
    charger_id: UUID
    connector_id: int
    state: Literal["active", "stopped"]
    weight: int
    started_at: AwareDatetime
    stopped_at: AwareDatetime | None
    tariff_id: UUID | None = None
    tariff_version: int | None = None
    currency: str | None = None
    energy_minor_per_kwh: int | None = None
    session_fee_minor: int | None = None


class Allocation(BaseModel):
    site_id: UUID
    charger_id: UUID
    connector_id: int
    target_w: int
    applied_w: int
    version: int
    applied_version: int


class PowerCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    tenant_id: UUID
    charger_id: UUID
    connector_id: ConnectorNumber
    target_w: CommandWatts
    version: CommandVersion
    issued_at: AwareDatetime
    expires_at: AwareDatetime


class CommandAck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    command_id: UUID
    connector_id: ConnectorNumber
    version: CommandVersion
    applied_w: CommandWatts


class SessionStore:
    def __init__(self, tx: FleetTransaction) -> None:
        self.tx = tx

    async def sessions(self, after: UUID | None, count: int) -> list[Session]:
        if after is not None and not await self.tx.rows(
            "SELECT 1 FROM control.sessions WHERE tenant_id = %s AND id = %s",
            (self.tx.tenant_id, after),
        ):
            raise InvalidCursorError
        rows = await self.tx.rows(
            f"SELECT {_SESSION_FIELDS} FROM control.sessions "
            "WHERE tenant_id = %s AND (%s::uuid IS NULL OR id > %s) ORDER BY id LIMIT %s",
            (self.tx.tenant_id, after, after, count),
        )
        return [Session.model_validate(row) for row in rows]

    async def allocations(self, after: ConnectorKey | None, count: int) -> list[Allocation]:
        if after is not None and not await self.tx.rows(
            "SELECT 1 FROM control.connectors WHERE tenant_id = %s "
            "AND charger_id = %s AND connector_id = %s",
            (self.tx.tenant_id, *after),
        ):
            raise InvalidCursorError
        charger_id, connector_id = after if after is not None else (None, None)
        rows = await self.tx.rows(
            """
            SELECT ch.site_id, c.charger_id, c.connector_id,
                COALESCE(a.target_w, 0) AS target_w, COALESCE(a.applied_w, 0) AS applied_w,
                COALESCE(a.version, 0) AS version,
                COALESCE(a.applied_version, 0) AS applied_version
            FROM control.connectors AS c
            JOIN control.chargers AS ch ON ch.tenant_id = c.tenant_id AND ch.id = c.charger_id
            LEFT JOIN control.allocations AS a ON a.tenant_id = c.tenant_id
                AND a.charger_id = c.charger_id AND a.connector_id = c.connector_id
            WHERE c.tenant_id = %s
                AND (%s::uuid IS NULL OR (c.charger_id, c.connector_id) > (%s, %s))
            ORDER BY c.charger_id, c.connector_id LIMIT %s
            """,
            (self.tx.tenant_id, charger_id, charger_id, connector_id, count),
        )
        return [Allocation.model_validate(row) for row in rows]

    async def _replay(self, key: str, request_hash: bytes) -> Session | None:
        if self.tx.principal_id is None:
            raise AdminRequiredError
        # Lock the caller's key before taking any charger or site locks.
        await self.tx.connection.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(2, pg_catalog.hashtext(%s))",
            (f"{self.tx.tenant_id}:{self.tx.principal_id}:{key}",),
        )
        rows = await self.tx.rows(
            "SELECT request_hash, response FROM control.session_idempotency "
            "WHERE tenant_id = %s AND principal_id = %s AND key = %s",
            (self.tx.tenant_id, self.tx.principal_id, key),
        )
        if not rows:
            return None
        if rows[0]["request_hash"] != request_hash:
            raise SessionConflictError("Idempotency-Key already used for a different request")
        return Session.model_validate(rows[0]["response"])

    async def start(self, request: StartSession, key: str) -> Session:
        fingerprint = f"start:{request.charger_id}:{request.connector_id}:{request.weight}"
        if request.tariff_id is not None:
            fingerprint += f":{request.tariff_id}"
        request_hash = sha256(fingerprint.encode("ascii")).digest()
        replay = await self._replay(key, request_hash)
        if replay is not None:
            return replay

        site_id = await self.tx.lock_charger(request.charger_id)
        if site_id is None:
            raise SessionNotFoundError("Connector not found")
        site_limit_w = await self.tx.lock_site(site_id)
        assert site_limit_w is not None  # The locked charger references this site.
        rows = await self.tx.rows(
            """
            SELECT s.id IS NOT NULL
                OR COALESCE(a.applied_w <> 0 OR a.version <> a.applied_version, false) AS occupied,
                (
                    site.maintenance_start IS NOT NULL
                    AND site.maintenance_end IS NOT NULL
                    AND statement_timestamp() >= site.maintenance_start
                    AND statement_timestamp() < site.maintenance_end
                ) AS in_maintenance
            FROM control.connectors AS c
            JOIN control.chargers AS ch ON ch.tenant_id = c.tenant_id AND ch.id = c.charger_id
            JOIN control.sites AS site ON site.tenant_id = ch.tenant_id AND site.id = ch.site_id
            LEFT JOIN control.sessions AS s ON s.tenant_id = c.tenant_id
                AND s.charger_id = c.charger_id AND s.connector_id = c.connector_id
                AND s.state = 'active'
            LEFT JOIN control.allocations AS a ON a.tenant_id = c.tenant_id
                AND a.charger_id = c.charger_id AND a.connector_id = c.connector_id
            WHERE c.tenant_id = %s AND c.charger_id = %s AND c.connector_id = %s
            """,
            (self.tx.tenant_id, request.charger_id, request.connector_id),
        )
        if not rows:
            raise SessionNotFoundError("Connector not found")
        if rows[0].get("in_maintenance"):
            raise SessionConflictError("Site is currently in a scheduled maintenance window")
        if rows[0]["occupied"]:
            raise SessionConflictError("Connector occupied or awaiting zero-power acknowledgement")
        await lock_billing_periods(self.tx)
        rows = await self.tx.rows(
            f"""
            INSERT INTO control.sessions
                (tenant_id, id, site_id, charger_id, connector_id, weight, tariff_id,
                 tariff_version, currency, energy_minor_per_kwh, session_fee_minor)
            SELECT %s, %s, %s, %s, %s, %s, t.id, t.version, t.currency,
                   t.energy_minor_per_kwh, t.session_fee_minor
            FROM (VALUES (%s::uuid)) AS choice(tariff_id)
            LEFT JOIN LATERAL (
                SELECT id, version, currency, energy_minor_per_kwh, session_fee_minor
                FROM control.tariffs WHERE tenant_id = %s AND id = choice.tariff_id
                ORDER BY version DESC LIMIT 1
            ) AS t ON true
            WHERE choice.tariff_id IS NULL OR t.id IS NOT NULL
            RETURNING {_SESSION_FIELDS}
            """,
            (
                self.tx.tenant_id,
                uuid4(),
                site_id,
                request.charger_id,
                request.connector_id,
                request.weight,
                request.tariff_id,
                self.tx.tenant_id,
            ),
        )
        if not rows:
            raise SessionNotFoundError("Tariff not found")
        session = Session.model_validate(rows[0])
        await self._record_transition(session, site_limit_w, key, request_hash)
        return session

    async def stop(self, session_id: UUID, key: str) -> Session:
        request_hash = sha256(f"stop:{session_id}".encode("ascii")).digest()
        replay = await self._replay(key, request_hash)
        if replay is not None:
            return replay

        rows = await self.tx.rows(
            "SELECT site_id FROM control.sessions WHERE tenant_id = %s AND id = %s",
            (self.tx.tenant_id, session_id),
        )
        if not rows:
            raise SessionNotFoundError("Session not found")
        site_id: UUID = rows[0]["site_id"]
        site_limit_w = await self.tx.lock_site(site_id)
        assert site_limit_w is not None  # The session references this historical site.
        # Wait for metering before taking a stop timestamp that bounds its readings.
        if not await self.tx.rows(
            "SELECT id FROM control.sessions WHERE tenant_id = %s AND id = %s "
            "AND state = 'active' FOR NO KEY UPDATE",
            (self.tx.tenant_id, session_id),
        ):
            raise SessionConflictError("Session is already stopped")
        await lock_billing_periods(self.tx)
        rows = await self.tx.rows(
            "UPDATE control.sessions SET state = 'stopped', "
            "stopped_at = GREATEST(started_at, statement_timestamp()) "
            "WHERE tenant_id = %s AND id = %s AND state = 'active' "
            f"RETURNING {_SESSION_FIELDS}",
            (self.tx.tenant_id, session_id),
        )
        session = Session.model_validate(rows[0])
        await self._record_transition(session, site_limit_w, key, request_hash)
        return session

    async def _record_transition(
        self, session: Session, site_limit_w: int, key: str, request_hash: bytes
    ) -> None:
        kind = "started" if session.stopped_at is None else "stopped"
        await self.tx.connection.execute(
            "INSERT INTO control.session_events (tenant_id, session_id, kind, occurred_at) "
            "VALUES (%s, %s, %s, %s)",
            (self.tx.tenant_id, session.id, kind, session.stopped_at or session.started_at),
        )
        await self._recompute(session.site_id, site_limit_w)
        await self.tx.connection.execute(
            "INSERT INTO control.session_idempotency "
            "(tenant_id, principal_id, key, request_hash, response) VALUES (%s, %s, %s, %s, %s)",
            (
                self.tx.tenant_id,
                self.tx.principal_id,
                key,
                request_hash,
                Jsonb(session.model_dump(mode="json")),
            ),
        )

    async def _recompute(self, site_id: UUID, site_limit_w: int) -> None:
        rows = await self.tx.rows(
            """
            SELECT c.charger_id, c.connector_id, c.power_limit_w AS connector_limit_w,
                ch.power_limit_w AS charger_limit_w, COALESCE(s.weight, 0) AS weight,
                COALESCE(a.target_w, 0) AS target_w, COALESCE(a.applied_w, 0) AS applied_w,
                COALESCE(a.version, 0) AS version,
                COALESCE(a.applied_version, 0) AS applied_version
            FROM control.connectors AS c
            JOIN control.chargers AS ch ON ch.tenant_id = c.tenant_id AND ch.id = c.charger_id
            LEFT JOIN control.sessions AS s ON s.tenant_id = c.tenant_id
                AND s.charger_id = c.charger_id AND s.connector_id = c.connector_id
                AND s.state = 'active'
            LEFT JOIN control.allocations AS a ON a.tenant_id = c.tenant_id
                AND a.charger_id = c.charger_id AND a.connector_id = c.connector_id
            WHERE c.tenant_id = %s AND ch.site_id = %s
              AND (s.id IS NOT NULL OR a.applied_w <> 0 OR a.version <> a.applied_version)
            """,
            (self.tx.tenant_id, site_id),
        )
        connectors = [
            ConnectorPower(
                key=(row["charger_id"], row["connector_id"]),
                connector_limit_w=row["connector_limit_w"],
                charger_limit_w=row["charger_limit_w"],
                weight=row["weight"],
                target_w=row["target_w"],
                applied_w=row["applied_w"],
                version=row["version"],
                applied_version=row["applied_version"],
            )
            for row in rows
        ]
        plan = plan_commands(site_limit_w, connectors)
        if not plan:
            return
        async with self.tx.connection.cursor() as cursor:
            await cursor.executemany(
                """
                INSERT INTO control.allocations
                    (tenant_id, charger_id, connector_id, target_w, applied_w,
                     version, applied_version)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, charger_id, connector_id) DO UPDATE
                    SET target_w = EXCLUDED.target_w, version = EXCLUDED.version
                """,
                [
                    (
                        self.tx.tenant_id,
                        *c.key,
                        target,
                        c.applied_w,
                        c.version + 1,
                        c.applied_version,
                    )
                    for c, target in plan
                ],
            )
            await cursor.executemany(
                """
                INSERT INTO control.power_commands
                    (tenant_id, id, charger_id, connector_id, target_w, version, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s, statement_timestamp() + interval '5 minutes')
                """,
                [(self.tx.tenant_id, uuid4(), *c.key, target, c.version + 1) for c, target in plan],
            )

    async def pending_commands(self, limit: int = 50) -> list[PowerCommand]:
        rows = await self.tx.rows(
            """
            SELECT p.id, p.tenant_id, p.charger_id, p.connector_id, p.target_w, p.version,
                   p.issued_at, p.expires_at
            FROM control.power_commands AS p
            JOIN control.allocations AS a USING (tenant_id, charger_id, connector_id)
            WHERE p.tenant_id = %s AND p.published_at IS NULL AND p.acknowledged_at IS NULL
              AND p.expires_at > statement_timestamp()
            ORDER BY (p.target_w >= a.applied_w), p.expires_at, p.id LIMIT %s
            """,
            (self.tx.tenant_id, limit),
        )
        return [PowerCommand.model_validate(row) for row in rows]

    async def mark_published(self, command_id: UUID) -> None:
        await self.tx.connection.execute(
            "UPDATE control.power_commands SET published_at = statement_timestamp() "
            "WHERE tenant_id = %s AND id = %s AND published_at IS NULL",
            (self.tx.tenant_id, command_id),
        )

    async def acknowledge(self, charger_id: UUID, ack: CommandAck) -> bool:
        """Accept the scoped ACK or its exact replay; the caller commits before broker ACK."""
        site_id = await self.tx.lock_charger(charger_id)
        if site_id is None:
            return False
        site_limit_w = await self.tx.lock_site(site_id)
        assert site_limit_w is not None  # The locked charger references this site.
        rows = await self.tx.rows(
            """
            SELECT p.acknowledged_at,
                (p.version = a.version AND p.target_w = a.target_w
                    AND a.applied_version < a.version) AS is_current
            FROM control.power_commands AS p
            JOIN control.allocations AS a USING (tenant_id, charger_id, connector_id)
            WHERE p.tenant_id = %s AND p.charger_id = %s AND p.connector_id = %s
              AND p.id = %s AND p.version = %s AND p.target_w = %s
            FOR NO KEY UPDATE OF p
            """,
            (
                self.tx.tenant_id,
                charger_id,
                ack.connector_id,
                ack.command_id,
                ack.version,
                ack.applied_w,
            ),
        )
        if not rows:
            return False
        if rows[0]["acknowledged_at"] is not None:
            return True
        if not rows[0]["is_current"]:
            return False
        # Measure expiry after waiting on both the site and command locks.
        accepted = await self.tx.rows(
            "UPDATE control.power_commands SET acknowledged_at = statement_timestamp() "
            "WHERE tenant_id = %s AND id = %s AND expires_at > statement_timestamp() RETURNING id",
            (self.tx.tenant_id, ack.command_id),
        )
        if not accepted:
            return False
        await self.tx.connection.execute(
            "UPDATE control.allocations SET applied_w = %s, applied_version = %s "
            "WHERE tenant_id = %s AND charger_id = %s AND connector_id = %s",
            (ack.applied_w, ack.version, self.tx.tenant_id, charger_id, ack.connector_id),
        )
        await self._recompute(site_id, site_limit_w)
        return True
