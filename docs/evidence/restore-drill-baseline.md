# Restore Drill Baseline

Status: **Planned.**

The `PostgreSQL restore evidence` workflow prepares a timestamped `pg_dump`
from disposable Compose PostgreSQL, restores to a distinct database, compares
fleet, session and billing records, and verifies role and RLS restrictions.
Record duration and reconciliation counts from its JSON artifact after a pass.

This is not an RDS backup or point-in-time restore. The current workstation
cannot run Docker or psql; AWS resources and tooling are not approved or
available. See the [restore runbook](../runbooks/operations.md#restore-drill).
