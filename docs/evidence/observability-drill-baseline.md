# Observability Drill Baseline

Status: **Measured for local signals only.**

## Hosted Result

[Operations run 47707463592](https://github.com/muhammadali182-q/herbie/actions/runs/47707463592)
passed at commit `715688e001e2f6bd1fed7bbf5538cef5a438444f` on GitHub-hosted
`ubuntu-26.04` (image `20261129.15.1`), with in-process ASGI, local stdout
capture, and Compose PostgreSQL 16.6. See `observability-drill.json` in the
[`operations-evidence`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463592/artifacts/16011871186)
artifact.

The probe returned a generic `404` and disclosed no session. The script found
one `tenant_access_denied` stdout event **11.62 ms** after injection. The
scripted response checks finished **15.51 ms** after local detection. Both
health checks returned `200`, and tenant B's admin could still read the same
active session.

## Local Drill

For QR-007, start one session for synthetic tenant B. Using a valid JWT for
tenant A's admin, send exactly one `GET /api/v1/tenants/{tenant_id}/sessions`
for B. Expect the generic `404 Tenant not found` response and one actual
JSON stdout event `tenant_access_denied` at `info` with reason `membership`.
The capture is cleared before injection so unrelated events are not counted.

Measure from sending the request to finding the event in local stdout
capture after the response. Record the injection, observation, and event UTC
timestamps, and measure the scripted response checks from local observation.
This interval includes handling the request and inspecting the capture. It is
not log delivery time or time to page an operator. The log does not carry a
request ID; isolation to one injected request is how this drill associates
the signal with the probe.

## Scripted Response

1. Capture the sanitized event and confirm the denial disclosed no session.
2. Stop after the one synthetic request. Check `/health/live` and
   `/health/ready` and verify B's authorized admin can still read the same
   active session from PostgreSQL. Readiness here is process-only.
3. Record timings and check results. If the signal, denial, health, or scope
   differs from expectations, fail the drill and investigate using the
   [incident runbook](../runbooks/operations.md#incident). Do not change any
   tenant memberships or reservations for this drill.

The [Operations Evidence workflow](../../.github/workflows/operations-evidence.yml)
uploads `observability-drill.json` in the `operations-evidence` artifact. It
includes only selected event fields and check results, not bearer tokens,
log streams, or session payloads.

**Scope: local signals only, on a hosted runner.** This does not verify cloud
log delivery or retention, dashboards, paging, request rates, queue depth or
age, allocation/billing metrics, dependency outages, or a human response.
Workflow artifact retention is not service log retention.
