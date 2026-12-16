# Restore Drill Baseline

Status: **Measured for a same-cluster logical restore.**

## Hosted Result

[PostgreSQL restore run 47707463535](https://github.com/muhammadali182-q/herbie/actions/runs/47707463535)
passed at commit `715688e001e2f6bd1fed7bbf5538cef5a438444f` on GitHub-hosted
`ubuntu-26.04` (image `20261129.15.1`). The source and destination databases
were in the same disposable Compose PostgreSQL 16.6 cluster. See
`postgres-restore-drill.json` in the
[`postgres-restore-evidence`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463535/artifacts/16011498886)
artifact.

The 70,264-byte dump took 0.214831 s, the logical restore took 0.275142 s,
and the full drill took 1.191907 s. All 121 checks passed with no mismatches.
Source counts were unchanged and the restored counts matched:

| Rows per table | Tables |
|---:|---|
| 2 | `tenants`, `principals`, `memberships`, `sites`, `chargers`, `connectors`, `tariffs`, `sessions`, `session_charges`, `invoices` |
| 4 | `session_events`, `session_meter_decisions` |
| 3 | `schema_migrations` |
| 0 | `fleet_audit`, `session_idempotency`, `allocations`, `power_commands` |

Migration versions and billing totals matched. The restored database passed
the owner-only connect and row-level security checks, including rejection of
a foreign-tenant site insert.

## Reproduction

The [PostgreSQL Restore Evidence workflow](../../.github/workflows/postgres-restore-evidence.yml)
takes a timestamped `pg_dump`, restores to a distinct database, compares the
source and restored records, and verifies role and RLS restrictions. See the
[restore runbook](../runbooks/operations.md#restore-drill).

This does not check cross-cluster restore or cluster-global role recovery,
HTTP authorization, workers, DynamoDB, or archive storage. It is not an RDS
backup, a point-in-time restore, or a production RTO/RPO measurement.
