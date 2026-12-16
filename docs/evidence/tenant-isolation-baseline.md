# Tenant Isolation Baseline

Measured at H.E.R.B.I.E. integrated candidate
[`715688e001e2f6bd1fed7bbf5538cef5a438444f`](https://github.com/muhammadali182-q/herbie/commit/715688e001e2f6bd1fed7bbf5538cef5a438444f)
in [Quality run `47707463515`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463515).

The Tenant system job passed all four
[isolation tests](../../backend/tests/system/test_tenant_isolation.py) against
Compose PostgreSQL 16.6 and DynamoDB Local. The in-process API used locally
signed JWTs and PostgreSQL memberships for three synthetic tenants.

- The migration CLI provisioned separate migration and serving roles. The
  serving role owned no objects, could not bypass RLS, and could not assume
  either privileged role or read the migration ledger. Rerunning the CLI as
  the migration role reported no pending migrations.
- Unscoped fleet queries returned no rows. Scoped SQL could not write foreign
  rows or reference another tenant's site or charger. Tenant scope cleared
  after commit and rollback, and tariff versions were append-only.
- Each tenant's admin read its own sites, chargers with connectors, and current
  tariff versions. The API denied viewer writes, invalid JWTs, missing or
  suspended memberships, and foreign resource or cursor inputs.
- Latest telemetry list and detail returned readings only for authorized,
  registered connectors, even with orphan readings in DynamoDB Local. Denied
  latest requests made no DynamoDB calls.

This does not verify a live identity provider, tenant export, or isolation on
live AWS. The broker ACL result is separate in the
[sessions and allocation baseline](sessions-and-allocation-baseline.md).
