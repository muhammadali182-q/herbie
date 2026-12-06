# Observability Drill Baseline

Status: **Planned.** No detection or response time has been measured yet.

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
