# Upgrade Compatibility Baseline

Status: **Measured for schema compatibility only.** Binary rollback was not tested.

## Hosted Result

[Operations run 47707463592](https://github.com/muhammadali182-q/herbie/actions/runs/47707463592)
passed at commit `715688e001e2f6bd1fed7bbf5538cef5a438444f` on GitHub-hosted
`ubuntu-26.04` (image `20261129.15.1`), with Compose PostgreSQL 16.6 and the
current in-process ASGI build. See `upgrade-compatibility.json` in the
[`operations-evidence`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463592/artifacts/16011871186)
artifact.

The `0003_billing.sql` expansion took **54.99 ms** with one unpriced synthetic
session active. The current app read that session, replayed the start without
creating a new session, and rejected active charge finalization. An N-column
SQL probe read and stopped the same session on the retained N+1 schema; the
current app reconciled one start and one completion.

## Schema Boundary

On disposable Compose PostgreSQL, schema N is `0001_control.sql` plus
`0002_sessions_and_power.sql`. N+1 adds only `0003_billing.sql`: nullable
tariff snapshot fields on sessions, indexes, and tables for meter decisions,
session charges and invoices. Both stages use the packaged SQL and the
migration helper's ordered, checksummed ledger. The test limits the initial
manifest to the first two files and requires exactly these three bundled
migrations for this baseline.

## Active Session Procedure

1. At N, resolve a synthetic admin membership and scope the serving role
   in PostgreSQL. Use an N-column SQL fixture to insert one unpriced active
   session, its start event, and an N-shaped idempotency record. Commit it
   and read it back before applying the migration. Assert the billing tables
   are absent at N.
2. Apply the real billing migration with that session still active. Check
   that the current ASGI app reads the same active session with null billing
   fields, replays the stored start without creating another session, and
   rejects charge finalization for the active session.
3. Use the N-column SQL probe again on the expanded schema to read and stop
   that same session and append its stop event. Verify through the current
   app that the session is stopped and usage shows one start and one
   completion. Check that the billing tables remain and the migration ledger
   has no pending work. No applied migration is removed.

The [Operations Evidence workflow](../../.github/workflows/operations-evidence.yml)
uploads `upgrade-compatibility.json` in the `operations-evidence` artifact.
It records applied migrations, the elapsed billing migration call, API
checks, session state, usage counts, and retained billing tables. Probes run
before and after DDL, not concurrently with it; migration time is not measured
service downtime.

## Rollback Limit

A passing run demonstrates the N-shaped SQL read/write contract, not a
binary rollback. No verified immutable sessions-only application artifact
was available. The fixture does not run an old API or worker or exercise
device power, telemetry, a metered charge, or uninterrupted traffic during a
rollout. To close the binary gap, rehearse a genuine N
release, upgrade to N+1, and redeploy N against the retained N+1 schema with
a synthetic session still active. Follow the
[rollback runbook](../runbooks/operations.md#deploy-and-rollback); do not drop
applied schema to make an old release work.
