"""In-process HTTP request counters and rolling latency percentiles."""

from collections import deque
from math import ceil

from pydantic import BaseModel


class ApiMetricsSnapshot(BaseModel):
    total_requests: int
    status_2xx: int
    status_4xx: int
    status_429: int
    status_5xx: int
    latency_p50_ms: float
    latency_p95_ms: float
    latency_p99_ms: float


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    index = max(0, min(len(sorted_values) - 1, ceil(len(sorted_values) * fraction) - 1))
    return round(sorted_values[index], 2)


class ApiMetrics:
    def __init__(self, *, window_size: int = 1_000) -> None:
        self._total = 0
        self._status_2xx = 0
        self._status_4xx = 0
        self._status_429 = 0
        self._status_5xx = 0
        self._latencies_ms: deque[float] = deque(maxlen=window_size)

    def record(self, status_code: int, duration_ms: float) -> None:
        self._total += 1
        if 200 <= status_code < 300:
            self._status_2xx += 1
        elif status_code == 429:
            self._status_429 += 1
            self._status_4xx += 1
        elif 400 <= status_code < 500:
            self._status_4xx += 1
        elif status_code >= 500:
            self._status_5xx += 1
        self._latencies_ms.append(max(0.0, duration_ms))

    def snapshot(self) -> ApiMetricsSnapshot:
        ordered = sorted(self._latencies_ms)
        return ApiMetricsSnapshot(
            total_requests=self._total,
            status_2xx=self._status_2xx,
            status_4xx=self._status_4xx,
            status_429=self._status_429,
            status_5xx=self._status_5xx,
            latency_p50_ms=_percentile(ordered, 0.50),
            latency_p95_ms=_percentile(ordered, 0.95),
            latency_p99_ms=_percentile(ordered, 0.99),
        )
