"""Tenant-scoped metering, operator charges, and platform usage invoices."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from psycopg import sql
from psycopg.rows import DictRow
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, model_validator

from herbie.telemetry.contracts import TelemetryEvent
from herbie.telemetry.repository import StoredTelemetry
from herbie.tenancy.fleet import FleetTransaction, InvalidCursorError

# Demo platform pricing, independent of operator tariffs.
_PLATFORM_CURRENCY = "USD"
_PLATFORM_RATE_MINOR = 5

type _Decision = Literal[
    "baseline",
    "new_boot",
    "advanced",
    "stale_boot",
    "stale_sequence",
    "stale_time",
    "regressed_counter",
]


class BillingNotFoundError(Exception):
    """The requested session is absent from the authorized tenant."""


class BillingConflictError(Exception):
    """The session or period cannot be finalized as requested."""


def _utc_timestamp(value: object) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone offset")
    try:
        return value.astimezone(UTC)
    except OverflowError as error:
        raise ValueError("Timestamp is out of UTC range") from error


BillingTimestamp = Annotated[datetime, BeforeValidator(_utc_timestamp)]


def _db_int(value: object) -> object:
    # Psycopg returns the integer-constrained NUMERIC columns as Decimal.
    return int(value) if isinstance(value, Decimal) else value


_DbInt = Annotated[int, BeforeValidator(_db_int)]


class InvoicePeriod(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    period_start: BillingTimestamp
    period_end: BillingTimestamp

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if self.period_end <= self.period_start:
            raise ValueError("period_end must follow period_start")
        return self


class Usage(BaseModel):
    period_start: BillingTimestamp | None
    period_end: BillingTimestamp | None
    starts: int
    completed_sessions: int


class Invoice(BaseModel):
    id: UUID
    period_start: BillingTimestamp
    period_end: BillingTimestamp
    starts: int
    completed_sessions: int
    currency: str
    rate_minor_per_completed_session: int
    total_minor: _DbInt
    created_at: BillingTimestamp


class SessionCharge(BaseModel):
    session_id: UUID
    tariff_id: UUID
    tariff_version: int
    currency: str
    energy_wh: _DbInt
    energy_minor_per_kwh: int
    energy_minor: _DbInt
    session_fee_minor: int
    total_minor: _DbInt
    charged_at: BillingTimestamp

    @property
    def id(self) -> UUID:
        return self.session_id


class _Checkpoint(BaseModel):
    boot_id: UUID
    boot_started_at: AwareDatetime
    sequence: int
    occurred_at: AwareDatetime
    cumulative_energy_wh: int
    energy_wh: _DbInt


def _meter_delta(previous: _Checkpoint | None, event: TelemetryEvent) -> tuple[_Decision, int]:
    if previous is None:
        return "baseline", 0
    new_boot = event.boot_id != previous.boot_id
    if new_boot:
        if event.boot_started_at <= previous.boot_started_at:
            return "stale_boot", 0
    elif event.boot_started_at != previous.boot_started_at:
        return "stale_boot", 0
    elif event.sequence <= previous.sequence:
        return "stale_sequence", 0
    if event.occurred_at < previous.occurred_at:
        return "stale_time", 0
    if new_boot:
        return "new_boot", 0
    delta = event.payload.cumulative_energy_wh - previous.cumulative_energy_wh
    return ("regressed_counter", 0) if delta < 0 else ("advanced", delta)


async def lock_billing_periods(tx: FleetTransaction, *, exclusive: bool = False) -> None:
    """Use key space 3, distinct from charger and session-idempotency locks."""
    lock = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    await tx.connection.execute(
        f"SELECT pg_catalog.{lock}(3, pg_catalog.hashtext(%s))", (str(tx.tenant_id),)
    )


class BillingStore:
    def __init__(
        self, tx: FleetTransaction, *, platform_rate_minor: int = _PLATFORM_RATE_MINOR
    ) -> None:
        self.tx = tx
        self._platform_rate_minor = platform_rate_minor

    async def _checkpoint(self, session_id: UUID) -> _Checkpoint | None:
        # The last advancing decision is the checkpoint; ignored readings never replace it.
        rows = await self.tx.rows(
            """
            SELECT boot_id, boot_started_at, sequence, occurred_at, cumulative_energy_wh, energy_wh
            FROM control.session_meter_decisions WHERE tenant_id = %s AND session_id = %s
              AND decision IN ('baseline', 'new_boot', 'advanced')
            ORDER BY boot_started_at DESC, sequence DESC LIMIT 1
            """,
            (self.tx.tenant_id, session_id),
        )
        return _Checkpoint.model_validate(rows[0]) if rows else None

    async def _existing_charge(self, session_id: UUID) -> SessionCharge | None:
        rows = await self.tx.rows(
            "SELECT * FROM control.session_charges WHERE tenant_id = %s AND session_id = %s",
            (self.tx.tenant_id, session_id),
        )
        return SessionCharge.model_validate(rows[0]) if rows else None

    async def meter(self, reading: StoredTelemetry) -> None:
        """Apply DynamoDB's accepted reading (also on retry) in the trusted tenant transaction."""
        event = reading.event
        if event.tenant_id != self.tx.tenant_id:
            raise ValueError("Meter reading does not match the transaction tenant")
        # Hot storage tolerates clock skew, but metering must not assign a known future event.
        if event.occurred_at > reading.received_at:
            return
        rows = await self.tx.rows(
            """
            SELECT id FROM control.sessions
            WHERE tenant_id = %s AND charger_id = %s AND connector_id = %s
              AND started_at <= %s AND %s <= COALESCE(stopped_at, statement_timestamp())
            ORDER BY started_at DESC, id DESC LIMIT 1 FOR NO KEY UPDATE
            """,
            (
                self.tx.tenant_id,
                event.charger_id,
                event.connector_id,
                event.occurred_at,
                event.occurred_at,
            ),
        )
        if not rows:
            return
        session_id: UUID = rows[0]["id"]
        # Read these in separate statements after the row lock, under READ COMMITTED.
        if await self._existing_charge(session_id) is not None:
            return
        previous = await self._checkpoint(session_id)
        decision, delta = _meter_delta(previous, event)
        await self.tx.connection.execute(
            """
            INSERT INTO control.session_meter_decisions
                (tenant_id, session_id, message_id, boot_id, boot_started_at, sequence, occurred_at,
                 cumulative_energy_wh, decision, delta_wh, energy_wh)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, session_id, message_id) DO NOTHING
            """,
            (
                self.tx.tenant_id,
                session_id,
                event.message_id,
                event.boot_id,
                event.boot_started_at,
                event.sequence,
                event.occurred_at,
                event.payload.cumulative_energy_wh,
                decision,
                delta,
                (previous.energy_wh if previous is not None else 0) + delta,
            ),
        )

    async def finalize_charge(self, session_id: UUID) -> SessionCharge:
        rows = await self.tx.rows(
            """
            SELECT stopped_at, tariff_id, tariff_version, currency,
                energy_minor_per_kwh, session_fee_minor
            FROM control.sessions WHERE tenant_id = %s AND id = %s FOR NO KEY UPDATE
            """,
            (self.tx.tenant_id, session_id),
        )
        if not rows:
            raise BillingNotFoundError("Session not found")
        existing = await self._existing_charge(session_id)
        if existing is not None:
            return existing
        session = rows[0]
        if session["stopped_at"] is None:
            raise BillingConflictError("Session is not stopped")
        if session["tariff_id"] is None:
            raise BillingConflictError("Session has no tariff snapshot")
        meter = await self._checkpoint(session_id)
        if meter is None:
            raise BillingConflictError("Session has no meter baseline")
        rate: int = session["energy_minor_per_kwh"]
        fee: int = session["session_fee_minor"]
        energy_minor = (meter.energy_wh * rate + 500) // 1000
        rows = await self.tx.rows(
            """
            INSERT INTO control.session_charges
                (tenant_id, session_id, tariff_id, tariff_version, currency, energy_wh,
                 energy_minor_per_kwh, energy_minor, session_fee_minor, total_minor)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
            """,
            (
                self.tx.tenant_id,
                session_id,
                session["tariff_id"],
                session["tariff_version"],
                session["currency"],
                meter.energy_wh,
                rate,
                energy_minor,
                fee,
                energy_minor + fee,
            ),
        )
        return SessionCharge.model_validate(rows[0])

    async def usage(
        self, period_start: datetime | None = None, period_end: datetime | None = None
    ) -> Usage:
        rows = await self.tx.rows(
            """
            SELECT count(*) FILTER (WHERE kind = 'started') AS starts,
                   count(*) FILTER (WHERE kind = 'stopped') AS completed_sessions
            FROM control.session_events WHERE tenant_id = %s
              AND (%s::timestamptz IS NULL OR occurred_at >= %s)
              AND (%s::timestamptz IS NULL OR occurred_at < %s)
            """,
            (self.tx.tenant_id, period_start, period_start, period_end, period_end),
        )
        return Usage(period_start=period_start, period_end=period_end, **rows[0])

    async def finalize_invoice(self, period: InvoicePeriod) -> Invoice:
        # Start/stop hold the shared lock from before timestamping through commit.
        await lock_billing_periods(self.tx, exclusive=True)
        start, end = period.period_start, period.period_end
        rows = await self.tx.rows(
            "SELECT * FROM control.invoices "
            "WHERE tenant_id = %s AND period_start < %s AND period_end > %s LIMIT 1",
            (self.tx.tenant_id, end, start),
        )
        if rows:
            existing = Invoice.model_validate(rows[0])
            if (existing.period_start, existing.period_end) == (start, end):
                return existing
            raise BillingConflictError("Invoice period overlaps an existing invoice")
        rows = await self.tx.rows(
            "SELECT %s::timestamptz <= statement_timestamp() AS closed", (end,)
        )
        if not rows[0]["closed"]:
            raise BillingConflictError("Invoice period has not closed")
        usage = await self.usage(start, end)
        rows = await self.tx.rows(
            """
            INSERT INTO control.invoices
                (tenant_id, id, period_start, period_end, starts, completed_sessions,
                 currency, rate_minor_per_completed_session, total_minor)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
            """,
            (
                self.tx.tenant_id,
                uuid4(),
                start,
                end,
                usage.starts,
                usage.completed_sessions,
                _PLATFORM_CURRENCY,
                self._platform_rate_minor,
                usage.completed_sessions * self._platform_rate_minor,
            ),
        )
        return Invoice.model_validate(rows[0])

    async def _page_rows(
        self, resource: Literal["session_charges", "invoices"], after: UUID | None, count: int
    ) -> list[DictRow]:
        table = sql.Identifier("control", resource)
        key = sql.Identifier("session_id" if resource == "session_charges" else "id")
        if after is not None and not await self.tx.rows(
            sql.SQL("SELECT 1 FROM {} WHERE tenant_id = %s AND {} = %s").format(table, key),
            (self.tx.tenant_id, after),
        ):
            raise InvalidCursorError
        return await self.tx.rows(
            sql.SQL(
                "SELECT * FROM {table} WHERE tenant_id = %s AND (%s::uuid IS NULL OR {key} > %s) "
                "ORDER BY {key} LIMIT %s"
            ).format(table=table, key=key),
            (self.tx.tenant_id, after, after, count),
        )

    async def charges(self, after: UUID | None, count: int) -> list[SessionCharge]:
        rows = await self._page_rows("session_charges", after, count)
        return [SessionCharge.model_validate(row) for row in rows]

    async def invoices(self, after: UUID | None, count: int) -> list[Invoice]:
        rows = await self._page_rows("invoices", after, count)
        return [Invoice.model_validate(row) for row in rows]
