"""HTTP API entry point."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import cache
from time import perf_counter
from typing import Any

import boto3
import structlog
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from psycopg import OperationalError
from pydantic import BaseModel

from herbie import __version__
from herbie.config import Settings, get_settings
from herbie.logging import configure_logging
from herbie.metrics import ApiMetrics, ApiMetricsSnapshot
from herbie.telemetry.dynamodb import DynamoTelemetryRepository
from herbie.telemetry.repository import TelemetryRepository
from herbie.tenancy.api import tenant_router
from herbie.tenancy.auth import JwtVerifier
from herbie.tenancy.fleet import PostgresFleet
from herbie.tenancy.ratelimit import TenantRateLimiter


class HealthResponse(BaseModel):
    """Stable health response contract."""

    status: str
    service: str
    version: str
    environment: str


class MetaResponse(BaseModel):
    """Public API metadata."""

    name: str
    version: str
    protocol: str
    phase: str


def create_app(
    settings: Settings | None = None, *, telemetry_repository: TelemetryRepository | None = None
) -> FastAPI:
    """Create an API instance with explicit settings for testability."""

    app_settings = settings or get_settings()
    configure_logging(app_settings.log_level)
    logger = structlog.get_logger("herbie.api")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "api_started",
            environment=app_settings.environment,
            version=__version__,
        )
        yield
        logger.info("api_stopped")

    application = FastAPI(
        title="H.E.R.B.I.E. Platform API",
        version=__version__,
        description="Multi-tenant EV charging management platform",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "If-Match"],
    )
    metrics = ApiMetrics()

    @application.middleware("http")
    async def track_request_metrics(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        started = perf_counter()
        response = await call_next(request)
        if request.url.path != "/api/v1/metrics":
            metrics.record(response.status_code, (perf_counter() - started) * 1000.0)
        return response

    @cache
    def telemetry() -> TelemetryRepository:
        if telemetry_repository is not None:
            return telemetry_repository
        client: Any = boto3.client(
            "dynamodb",
            endpoint_url=app_settings.dynamodb_endpoint,
            region_name=app_settings.dynamodb_region,
        )
        return DynamoTelemetryRepository(client, app_settings.dynamodb_telemetry_table)

    dsn = app_settings.database_url
    fleet = PostgresFleet(dsn.get_secret_value()) if dsn else None
    issuer, audience, key = (
        app_settings.oidc_issuer,
        app_settings.oidc_audience,
        app_settings.oidc_public_key,
    )
    verifier = JwtVerifier(issuer, audience, key) if issuer and audience and key else None
    limiter = (
        TenantRateLimiter(
            app_settings.tenant_rate_limit_per_minute,
            app_settings.tenant_rate_limit_burst,
        )
        if app_settings.tenant_rate_limit_per_minute > 0
        else None
    )
    application.include_router(
        tenant_router(
            fleet,
            verifier,
            telemetry,
            limiter,
            platform_session_rate_minor=app_settings.platform_session_rate_minor,
        )
    )

    @application.get("/health/live", response_model=HealthResponse, tags=["health"])
    async def liveness() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service="api",
            version=__version__,
            environment=app_settings.environment,
        )

    @application.get("/health/ready", response_model=HealthResponse, tags=["health"])
    async def readiness(response: Response) -> HealthResponse:
        if fleet is not None:
            try:
                await fleet.check_ready()
            except OperationalError:
                logger.warning("readiness_database_unavailable")
                response.status_code = 503
                return HealthResponse(
                    status="degraded",
                    service="api",
                    version=__version__,
                    environment=app_settings.environment,
                )
        return HealthResponse(
            status="ready",
            service="api",
            version=__version__,
            environment=app_settings.environment,
        )

    @application.get("/api/v1/meta", response_model=MetaResponse, tags=["platform"])
    async def metadata() -> MetaResponse:
        return MetaResponse(
            name="H.E.R.B.I.E.",
            version=__version__,
            protocol="simplified-mqtt-v1",
            phase="foundation",
        )

    @application.get("/api/v1/metrics", response_model=ApiMetricsSnapshot, tags=["platform"])
    async def api_metrics() -> ApiMetricsSnapshot:
        return metrics.snapshot()

    return application


app = create_app()


def run() -> None:
    """Run the API through the package console script."""

    settings = get_settings()
    uvicorn.run(
        "herbie.main:app",
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
    )


if __name__ == "__main__":  # pragma: no cover - module execution guard
    run()
