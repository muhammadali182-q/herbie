"""Typed application configuration."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="HERBIE_",
        extra="ignore",
        case_sensitive=False,
        frozen=True,
    )

    environment: str = "local"
    log_level: str = "INFO"
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: tuple[str, ...] = (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )
    tenant_rate_limit_per_minute: int = Field(default=600, ge=0, le=100_000)
    tenant_rate_limit_burst: int = Field(default=300, ge=1, le=100_000)
    platform_session_rate_minor: int = Field(default=5, ge=0, le=100_000)

    database_url: SecretStr | None = None
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_public_key: str | None = None
    amqp_url: str = "amqp://herbie:local_only@localhost:5672/%2F"
    amqp_prefetch: int = Field(default=100, ge=1, le=10_000)
    telemetry_max_payload_bytes: int = Field(default=65_536, ge=1_024, le=1_048_576)
    telemetry_max_future_skew_seconds: int = Field(default=300, ge=0, le=86_400)
    telemetry_retry_limit: int = Field(default=3, ge=0, le=20)
    telemetry_retry_delay_ms: int = Field(default=5_000, ge=100, le=3_600_000)
    telemetry_shutdown_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    registered_devices: tuple[str, ...] = ()
    worker_role: Literal["telemetry", "archive", "control"] = "telemetry"
    mqtt_host: str = "localhost"
    mqtt_port: int = Field(default=1883, ge=1, le=65535)

    dynamodb_endpoint: str | None = "http://localhost:8001"
    dynamodb_region: str = "us-east-1"
    dynamodb_telemetry_table: str = "herbie-telemetry-local"
    telemetry_event_retention_days: int = Field(default=14, ge=1, le=365)
    telemetry_replay_retention_days: int = Field(default=180, ge=180, le=3_650)
    s3_endpoint: str | None = "http://localhost:9000"
    s3_region: str = "us-east-1"
    s3_bucket: str = "herbie-raw-local"
    s3_kms_key_id: str | None = None
    s3_allow_unsupported_public_access_block: bool = False
    s3_allow_unencrypted_objects: bool = False
    archive_flush_interval_seconds: float = Field(default=5.0, gt=0, le=3_600)
    archive_batch_limit: int = Field(default=1_000, ge=1, le=10_000)

    @field_validator(
        "database_url", "oidc_issuer", "oidc_audience", "oidc_public_key", mode="before"
    )
    @classmethod
    def unset_optional_tenant_config(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def validate_telemetry_retention(self) -> Self:
        if self.telemetry_replay_retention_days <= self.telemetry_event_retention_days:
            raise ValueError("telemetry replay retention must exceed event retention")
        for entry in self.registered_devices:
            parts = entry.split("/")
            if len(parts) != 2 or not all(parts):
                raise ValueError(
                    "registered devices must use '<tenant UUID>/<charger UUID>' entries"
                )
        if self.s3_kms_key_id and self.s3_allow_unencrypted_objects:
            raise ValueError("an S3 KMS key cannot be combined with unencrypted objects")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return one immutable settings view per process."""

    return Settings()
