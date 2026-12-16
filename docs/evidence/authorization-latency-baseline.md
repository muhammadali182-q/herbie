# Authorization Latency Baseline

Status: **Measured for the bounded QR-004 workload.**

## Hosted Result

[Operations run 47707463592](https://github.com/muhammadali182-q/herbie/actions/runs/47707463592)
passed at commit `715688e001e2f6bd1fed7bbf5538cef5a438444f` on GitHub-hosted
`ubuntu-26.04` (image `20261129.15.1`), with in-process ASGI and Compose
PostgreSQL 16.6 on loopback. See `authorization-latency.json` in the
[`operations-evidence`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463592/artifacts/16011871186)
artifact.

At concurrency four, all 200 measured requests returned the expected status
(50 of each), with zero errors. The 50 successful starts measured **p95
34.96 ms** and **p99 42.65 ms**, passing the bounded p95 target of 1,000 ms.
Reconciliation found 52 active sessions for tenant A including warm-up, and
none for tenant B.

## Workload

The bounded baseline sends `POST /api/v1/tenants/{tenant_id}/sessions` through
the real app using in-process ASGI. It seeds two synthetic tenants, each with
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
