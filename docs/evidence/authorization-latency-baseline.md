# Authorization Latency Baseline

Status: **Planned.** QR-004 has no measured result or sub-second claim yet.

## Workload

The bounded baseline sends `POST /api/v1/tenants/{tenant_id}/sessions` through
the real app using in-process ASGI on GitHub-hosted Ubuntu and the Compose
PostgreSQL 16.6 service on loopback. It seeds two synthetic tenants, each with
an admin, a viewer, one site and one charger. Tenant A has 52 connectors;
tenant B has one. The pytest fixture signs JWTs before timing starts. No live
identity provider or AWS credentials are used.

Run two warm-up waves (8 requests), then 50 measured waves (200 requests).
Each wave issues the four requests below concurrently and waits for all four
before the next wave. There is no fixed arrival rate and there are no retries.

| Requests per measured wave | Expected outcome |
|---|---|
| Tenant A admin starts on a fresh A connector with a fresh key | `201`, correct active session |
| Tenant A admin requests a start on tenant B's configured connector | `404`, tenant not found |
| Tenant A viewer requests a start on A | `403`, administrator required |
| A signed token with the wrong audience requests a start on A | `401`, invalid bearer token |

Each timed call has a five-second request deadline. Timing starts at the
client call and ends when the response is received or the call fails. It
includes JWT verification and, where applicable, PostgreSQL connection and
membership lookup, tenant scope, session write, allocation and outbox work.
Client-side response validation, setup, and warm-up are not timed samples.

## Evidence

The [Operations Evidence workflow](../../.github/workflows/operations-evidence.yml)
uploads `authorization-latency.json` in the `operations-evidence` artifact. It
records the commit, runner, PostgreSQL version, measured duration, attempts
per second, raw measured samples, expected and observed statuses, and errors.
Expected denials are not errors; wrong responses, timeouts, and client
failures are. Empirical nearest-rank p50, p95, and p99 are reported for all
attempts together and separately per outcome; each 50-sample p99 is the
maximum for that case. The bounded check requires zero errors, exactly 52
durable active sessions for A (including warm-up) and none for B, and an
allowed-start p95 strictly below 1,000 ms. Denials cannot lower that p95.
The report leaves the threshold result unset when correctness checks fail.

This is not a production traffic mix or an end-to-end charging measurement.
It does not measure ingress, TLS, a live identity provider, a device ACK,
broker or telemetry load, sustained load, or production latency.
