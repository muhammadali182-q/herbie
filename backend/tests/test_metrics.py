"""Unit tests for HTTP request counters and rolling latency percentiles."""

from fastapi.testclient import TestClient

from herbie.config import Settings
from herbie.main import create_app
from herbie.metrics import ApiMetrics


def test_metrics_tracks_status_classes_and_percentiles() -> None:
    metrics = ApiMetrics(window_size=10)
    empty = metrics.snapshot()
    assert empty.total_requests == 0
    assert empty.latency_p95_ms == 0.0

    for ms in (5.0, 10.0, 20.0, 50.0, 100.0):
        metrics.record(200, ms)
    metrics.record(401, 12.0)
    metrics.record(429, 3.0)
    metrics.record(503, 80.0)

    snap = metrics.snapshot()
    assert snap.total_requests == 8
    assert snap.status_2xx == 5
    assert snap.status_4xx == 2
    assert snap.status_429 == 1
    assert snap.status_5xx == 1
    assert snap.latency_p50_ms == 12.0
    assert snap.latency_p95_ms == 100.0
    assert snap.latency_p99_ms == 100.0


def test_metrics_endpoint_records_api_traffic_without_self_counting() -> None:
    app = create_app(Settings(environment="test", _env_file=None))

    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/api/v1/meta").status_code == 200
        assert client.get("/does-not-exist").status_code == 404

        first = client.get("/api/v1/metrics")
        second = client.get("/api/v1/metrics")

    assert first.status_code == 200
    body = first.json()
    assert body["total_requests"] == 3
    assert body["status_2xx"] == 2
    assert body["status_4xx"] == 1
    assert body["status_5xx"] == 0
    assert body["latency_p50_ms"] >= 0.0
    assert second.json()["total_requests"] == 3
