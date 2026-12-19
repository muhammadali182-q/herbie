"""Per-tenant token-bucket rate limiting to isolate noisy neighbors."""

from collections.abc import Callable
from dataclasses import dataclass
from math import ceil
from time import monotonic
from uuid import UUID


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated_at: float


class TenantRateLimiter:
    """In-memory token bucket keyed by tenant ID."""

    def __init__(
        self,
        requests_per_minute: int,
        burst: int,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if requests_per_minute < 0:
            raise ValueError("requests_per_minute must be non-negative")
        if burst < 1:
            raise ValueError("burst must be at least 1")
        self._rate_per_second = requests_per_minute / 60.0
        self._burst = float(burst)
        self._clock = clock
        self._buckets: dict[UUID, _Bucket] = {}

    def check(self, tenant_id: UUID) -> int | None:
        """Consume one token for tenant_id, or return Retry-After seconds if throttled."""
        if self._rate_per_second <= 0.0:
            return None

        now = self._clock()
        bucket = self._buckets.get(tenant_id)
        if bucket is None:
            bucket = _Bucket(tokens=self._burst, updated_at=now)
            self._buckets[tenant_id] = bucket
        else:
            elapsed = max(0.0, now - bucket.updated_at)
            bucket.tokens = min(self._burst, bucket.tokens + elapsed * self._rate_per_second)
            bucket.updated_at = now

        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return None

        deficit = 1.0 - bucket.tokens
        return max(1, ceil(deficit / self._rate_per_second))
