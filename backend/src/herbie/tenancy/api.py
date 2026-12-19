"""Operator fleet routes; authorization precedes both data-store reads."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import structlog
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import IntegrityError, OperationalError
from pydantic import BaseModel

from herbie.domain.billing import (
    BillingConflictError,
    BillingNotFoundError,
    BillingStore,
    BillingTimestamp,
    Invoice,
    InvoicePeriod,
    SessionCharge,
    Usage,
)
from herbie.domain.power import ConnectorKey
from herbie.domain.sessions import (
    Allocation,
    Session,
    SessionConflictError,
    SessionNotFoundError,
    SessionStore,
    StartSession,
)
from herbie.telemetry.contracts import ChargerStatus, TelemetryEvent
from herbie.telemetry.repository import StoredTelemetry, TelemetryRepository
from herbie.tenancy.auth import InvalidToken, Principal, TokenVerifier
from herbie.tenancy.fleet import (
    AdminRequiredError,
    Charger,
    FleetConflictError,
    FleetRecord,
    FleetTransaction,
    InvalidCursorError,
    MembershipRequiredError,
    PostgresFleet,
    Site,
    Tariff,
    TariffInput,
)
from herbie.tenancy.ratelimit import TenantRateLimiter

Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=100)]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]
bearer = HTTPBearer(auto_error=False)
logger = structlog.get_logger("herbie.tenancy")


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None = None


class ConnectorAlert(BaseModel):
    kind: Literal["faulted", "offline"]
    site_id: UUID
    site_name: str
    charger_id: UUID
    charger_name: str
    connector_id: int
    occurred_at: datetime
    detail: str


class TenantExport(BaseModel):
    tenant_id: UUID
    exported_at: datetime
    sites: list[Site]
    chargers: list[Charger]
    tariffs: list[Tariff]
    sessions: list[Session]
    charges: list[SessionCharge]
    invoices: list[Invoice]


def _cursor_value(tenant_id: UUID, resource: str, cursor: str) -> str:
    tenant, label, anchor = cursor.split("/")
    if tenant != str(tenant_id) or label != resource:
        raise InvalidCursorError
    return anchor


def _offset(tenant_id: UUID, resource: str, cursor: str | None) -> UUID | None:
    if cursor is None:
        return None
    try:
        return UUID(_cursor_value(tenant_id, resource, cursor))
    except ValueError as error:
        raise InvalidCursorError from error


def _allocation_offset(tenant_id: UUID, cursor: str | None) -> ConnectorKey | None:
    if cursor is None:
        return None
    try:
        charger, connector = _cursor_value(tenant_id, "allocations", cursor).split(":")
        number = int(connector)
        if not 1 <= number <= 64:
            raise InvalidCursorError
        return UUID(charger), number
    except ValueError as error:
        raise InvalidCursorError from error


def _page[T: FleetRecord | Session | SessionCharge | Invoice](
    rows: list[T], tenant_id: UUID, resource: str, limit: int
) -> Page[T]:
    items = rows[:limit]
    cursor = f"{tenant_id}/{resource}/{items[-1].id}" if len(rows) > limit else None
    return Page(items=items, next_cursor=cursor)


def _latest_in_fleet(
    tenant_id: UUID, chargers: list[Charger], readings: list[StoredTelemetry | None]
) -> list[TelemetryEvent]:
    allowed = {
        (charger.id, connector.id) for charger in chargers for connector in charger.connectors
    }
    return [
        reading.event
        for reading in readings
        if reading is not None
        and reading.event.tenant_id == tenant_id
        and (reading.event.charger_id, reading.event.connector_id) in allowed
    ]


def _detect_alerts(
    tenant_id: UUID,
    sites: list[Site],
    chargers: list[Charger],
    readings: list[StoredTelemetry | None],
    now: datetime,
) -> list[ConnectorAlert]:
    sites_by_id = {site.id: site for site in sites}
    chargers_by_id = {charger.id: charger for charger in chargers}
    events = _latest_in_fleet(tenant_id, chargers, readings)
    found: list[ConnectorAlert] = []

    for event in events:
        charger = chargers_by_id[event.charger_id]
        site = sites_by_id.get(charger.site_id)
        if site is None:
            continue
        if event.payload.status == ChargerStatus.FAULTED:
            found.append(
                ConnectorAlert(
                    kind="faulted",
                    site_id=site.id,
                    site_name=site.name,
                    charger_id=charger.id,
                    charger_name=charger.name,
                    connector_id=event.connector_id,
                    occurred_at=event.occurred_at,
                    detail="Charger reported faulted status",
                )
            )
        if site.offline_alert_after_s is not None:
            age_s = int((now - event.occurred_at).total_seconds())
            if age_s > site.offline_alert_after_s:
                found.append(
                    ConnectorAlert(
                        kind="offline",
                        site_id=site.id,
                        site_name=site.name,
                        charger_id=charger.id,
                        charger_name=charger.name,
                        connector_id=event.connector_id,
                        occurred_at=event.occurred_at,
                        detail=(
                            f"Last reading {age_s}s ago (threshold {site.offline_alert_after_s}s)"
                        ),
                    )
                )
    return found


def tenant_router(
    fleet: PostgresFleet | None,
    tokens: TokenVerifier | None,
    telemetry: Callable[[], TelemetryRepository],
    rate_limiter: TenantRateLimiter | None = None,
    platform_session_rate_minor: int = 5,
) -> APIRouter:
    """Attach the same verified membership check to all tenant endpoints."""
    router = APIRouter(prefix="/api/v1/tenants/{tenant_id}", tags=["tenant fleet"])

    def authenticate(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Principal:
        if tokens is None or fleet is None:
            raise HTTPException(503, "Tenant API not configured")
        if credentials is not None:
            try:
                return tokens.verify(credentials.credentials)
            except InvalidToken:
                pass
        raise HTTPException(401, "Invalid bearer token", headers={"WWW-Authenticate": "Bearer"})

    Verified = Annotated[Principal, Depends(authenticate)]  # noqa: N806

    @asynccontextmanager
    async def scoped(
        principal: Principal, tenant_id: UUID, *, write: bool = False
    ) -> AsyncIterator[FleetTransaction]:
        assert fleet is not None  # The authentication dependency requires a configured fleet.
        if rate_limiter is not None:
            retry_after = rate_limiter.check(tenant_id)
            if retry_after is not None:
                logger.info(
                    "tenant_rate_limited",
                    tenant_id=str(tenant_id),
                    retry_after_s=retry_after,
                )
                raise HTTPException(
                    429,
                    "Tenant rate limit exceeded",
                    headers={"Retry-After": str(retry_after)},
                )
        try:
            async with fleet.transaction(principal, tenant_id, write=write) as transaction:
                yield transaction
        except MembershipRequiredError:
            logger.info("tenant_access_denied", reason="membership")
            raise HTTPException(404, "Tenant not found") from None
        except AdminRequiredError:
            logger.info("tenant_access_denied", reason="admin_required")
            raise HTTPException(403, "Tenant administrator required") from None
        except InvalidCursorError:
            raise HTTPException(400, "Cursor not valid in this fleet") from None
        except (SessionNotFoundError, BillingNotFoundError) as error:
            raise HTTPException(404, str(error)) from None
        except (SessionConflictError, BillingConflictError) as error:
            raise HTTPException(409, str(error)) from None
        except (FleetConflictError, IntegrityError):
            raise HTTPException(409, "Fleet record conflicts with tenant configuration") from None
        except OperationalError:
            logger.warning("fleet_database_unavailable")
            raise HTTPException(503, "Fleet database unavailable") from None

    @router.get("/sites")
    async def sites(
        tenant_id: UUID, principal: Verified, limit: Limit = 25, cursor: Cursor = None
    ) -> Page[Site]:
        async with scoped(principal, tenant_id) as tx:
            rows = await tx.sites(_offset(tx.tenant_id, "sites", cursor), limit + 1)
            return _page(rows, tx.tenant_id, "sites", limit)

    @router.post("/sites")
    async def save_site(tenant_id: UUID, principal: Verified, site: Site) -> Site:
        async with scoped(principal, tenant_id, write=True) as tx:
            return await tx.save_site(site)

    @router.get("/chargers")
    async def chargers(
        tenant_id: UUID, principal: Verified, limit: Limit = 25, cursor: Cursor = None
    ) -> Page[Charger]:
        async with scoped(principal, tenant_id) as tx:
            rows = await tx.chargers(_offset(tx.tenant_id, "chargers", cursor), limit + 1)
            return _page(rows, tx.tenant_id, "chargers", limit)

    @router.post("/chargers")
    async def save_charger(tenant_id: UUID, principal: Verified, charger: Charger) -> Charger:
        async with scoped(principal, tenant_id, write=True) as tx:
            return await tx.save_charger(charger)

    @router.get("/tariffs")
    async def tariffs(
        tenant_id: UUID, principal: Verified, limit: Limit = 25, cursor: Cursor = None
    ) -> Page[Tariff]:
        async with scoped(principal, tenant_id) as tx:
            rows = await tx.tariffs(_offset(tx.tenant_id, "tariffs", cursor), limit + 1)
            return _page(rows, tx.tenant_id, "tariffs", limit)

    @router.post("/tariffs", status_code=201)
    async def append_tariff(tenant_id: UUID, principal: Verified, tariff: TariffInput) -> Tariff:
        async with scoped(principal, tenant_id, write=True) as tx:
            return await tx.append_tariff(tariff)

    @router.get("/sessions")
    async def sessions(
        tenant_id: UUID, principal: Verified, limit: Limit = 25, cursor: Cursor = None
    ) -> Page[Session]:
        async with scoped(principal, tenant_id) as tx:
            after = _offset(tx.tenant_id, "sessions", cursor)
            rows = await SessionStore(tx).sessions(after, limit + 1)
            return _page(rows, tx.tenant_id, "sessions", limit)

    @router.post("/sessions", status_code=201)
    async def start_session(
        tenant_id: UUID, principal: Verified, session: StartSession, key: IdempotencyKey
    ) -> Session:
        async with scoped(principal, tenant_id, write=True) as tx:
            return await SessionStore(tx).start(session, key)

    @router.post("/sessions/{session_id}/stop")
    async def stop_session(
        tenant_id: UUID, session_id: UUID, principal: Verified, key: IdempotencyKey
    ) -> Session:
        async with scoped(principal, tenant_id, write=True) as tx:
            return await SessionStore(tx).stop(session_id, key)

    @router.get("/billing/charges")
    async def charges(
        tenant_id: UUID, principal: Verified, limit: Limit = 25, cursor: Cursor = None
    ) -> Page[SessionCharge]:
        async with scoped(principal, tenant_id) as tx:
            after = _offset(tx.tenant_id, "charges", cursor)
            rows = await BillingStore(tx).charges(after, limit + 1)
            return _page(rows, tx.tenant_id, "charges", limit)

    @router.post("/billing/charges/{session_id}")
    async def finalize_charge(
        tenant_id: UUID, session_id: UUID, principal: Verified
    ) -> SessionCharge:
        async with scoped(principal, tenant_id, write=True) as tx:
            return await BillingStore(tx).finalize_charge(session_id)

    @router.get("/billing/usage")
    async def usage(
        tenant_id: UUID,
        principal: Verified,
        period_start: BillingTimestamp | None = None,
        period_end: BillingTimestamp | None = None,
    ) -> Usage:
        async with scoped(principal, tenant_id) as tx:
            if (period_start is None) != (period_end is None) or (
                period_start is not None and period_end is not None and period_end <= period_start
            ):
                raise HTTPException(422, "Supply both period_start and a later period_end")
            return await BillingStore(tx).usage(period_start, period_end)

    @router.get("/billing/invoices")
    async def invoices(
        tenant_id: UUID, principal: Verified, limit: Limit = 25, cursor: Cursor = None
    ) -> Page[Invoice]:
        async with scoped(principal, tenant_id) as tx:
            after = _offset(tx.tenant_id, "invoices", cursor)
            rows = await BillingStore(tx).invoices(after, limit + 1)
            return _page(rows, tx.tenant_id, "invoices", limit)

    @router.post("/billing/invoices")
    async def finalize_invoice(
        tenant_id: UUID, principal: Verified, period: InvoicePeriod
    ) -> Invoice:
        async with scoped(principal, tenant_id, write=True) as tx:
            return await BillingStore(
                tx, platform_rate_minor=platform_session_rate_minor
            ).finalize_invoice(period)

    @router.get("/allocations")
    async def allocations(
        tenant_id: UUID, principal: Verified, limit: Limit = 25, cursor: Cursor = None
    ) -> Page[Allocation]:
        """List connector targets and ACK state, including zero for never-commanded connectors."""
        async with scoped(principal, tenant_id) as tx:
            after = _allocation_offset(tx.tenant_id, cursor)
            rows = await SessionStore(tx).allocations(after, limit + 1)
            items = rows[:limit]
            if len(rows) <= limit:
                return Page(items=items)
            last = items[-1]
            return Page(
                items=items,
                next_cursor=f"{tx.tenant_id}/allocations/{last.charger_id}:{last.connector_id}",
            )

    @router.get("/chargers/latest")
    async def latest(
        tenant_id: UUID, principal: Verified, limit: Limit = 25, cursor: Cursor = None
    ) -> Page[TelemetryEvent]:
        async with scoped(principal, tenant_id) as tx:
            resolved = tx.tenant_id
            fleet_page = _page(
                await tx.chargers(_offset(resolved, "latest", cursor), limit + 1),
                resolved,
                "latest",
                limit,
            )
        if not fleet_page.items:
            return Page(items=[])
        try:
            readings = await telemetry().list_latest_for_tenant(resolved)
        except (BotoCoreError, ClientError):
            raise HTTPException(503, "Telemetry database unavailable") from None
        return Page(
            items=_latest_in_fleet(resolved, fleet_page.items, list(readings)),
            next_cursor=fleet_page.next_cursor,
        )

    @router.get("/chargers/{charger_id}/latest")
    async def charger_latest(
        tenant_id: UUID, charger_id: UUID, principal: Verified
    ) -> Page[TelemetryEvent]:
        async with scoped(principal, tenant_id) as tx:
            resolved = tx.tenant_id
            charger = await tx.charger(charger_id)
            if charger is None:
                raise HTTPException(404, "Charger not found")
        try:
            repository = telemetry()
            readings = await asyncio.gather(
                *(
                    repository.latest_for_connector(resolved, charger.id, connector.id)
                    for connector in charger.connectors
                )
            )
        except (BotoCoreError, ClientError):
            raise HTTPException(503, "Telemetry database unavailable") from None
        return Page(items=_latest_in_fleet(resolved, [charger], readings))

    @router.get("/alerts")
    async def alerts(tenant_id: UUID, principal: Verified) -> Page[ConnectorAlert]:
        async with scoped(principal, tenant_id) as tx:
            resolved = tx.tenant_id
            tenant_sites = await tx.sites(None, 1000)
            tenant_chargers = await tx.chargers(None, 1000)
        if not tenant_chargers:
            return Page(items=[])
        try:
            readings = await telemetry().list_latest_for_tenant(resolved)
        except (BotoCoreError, ClientError):
            raise HTTPException(503, "Telemetry database unavailable") from None
        return Page(
            items=_detect_alerts(
                resolved, tenant_sites, tenant_chargers, list(readings), datetime.now(UTC)
            )
        )

    @router.get("/export")
    async def export_tenant(tenant_id: UUID, principal: Verified) -> TenantExport:
        async with scoped(principal, tenant_id, write=True) as tx:
            resolved = tx.tenant_id
            session_store = SessionStore(tx)
            billing_store = BillingStore(tx, platform_rate_minor=platform_session_rate_minor)
            return TenantExport(
                tenant_id=resolved,
                exported_at=datetime.now(UTC),
                sites=await tx.sites(None, 1000),
                chargers=await tx.chargers(None, 1000),
                tariffs=await tx.tariffs(None, 1000),
                sessions=await session_store.sessions(None, 1000),
                charges=await billing_store.charges(None, 1000),
                invoices=await billing_store.invoices(None, 1000),
            )

    return router
