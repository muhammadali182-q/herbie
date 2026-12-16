# ADR-0008: PostgreSQL Tenant Context and Fleet Authority

- Status: Accepted for the PostgreSQL and API boundary
- Date: 2026-12-06
- Deciders: H.E.R.B.I.E. project team
- Requirements: FR-001, FR-002, FR-005, QR-011

## Decision

Verify the access token before database access. Match its issuer and subject
against the principal directory and active tenant memberships. The URL selects
one of those memberships; it is not evidence of membership. Ignore token
tenant claims and reject tenant identifiers in write bodies.

Apply the verified tenant UUID using a parameterized, transaction-local
`set_config('app.tenant_id', ..., true)`. Tenant tables have forced PostgreSQL
row-level security (RLS) and tenant-inclusive foreign keys. The serving role
does not own tables, cannot bypass RLS, and cannot assume a privileged role.
Expose membership discovery through a narrow principal-filtered database
function, not by giving the serving role an unscoped fleet query.

Use versioned migrations with a separate provisioning login. Keep tariff
versions append-only and fleet mutation audit records in the write transaction.
DynamoDB reads start only after the same membership check and use its tenant
key; charger-specific reads first verify fleet membership in PostgreSQL.

## Alternatives

| Alternative | Reason not selected |
|---|---|
| Filter only in application repositories | One missed filter exposes a neighboring tenant |
| Trust tenant claims or a caller-supplied tenant header | Cannot enforce current membership or suspension |
| Separate database per tenant | Adds provisioning and operations without evidence of a need at demonstrator scale |

## Acceptance Criteria

- A clean PostgreSQL instance applies migrations twice without duplicating work.
- Direct SQL as the serving role cannot read an unscoped fleet or write a row
  for another tenant; a cross-tenant foreign key is rejected.
- Three synthetic tenants hold independent fleet and tariff configuration.
- Verified tokens cannot read or write another tenant through the API; token
  tenant claims, forged write bodies, and out-of-scope cursors do not grant access.
- Tenant-scoped latest telemetry returns only the authorized tenant's fleet.

## Limitations and Follow-up

RLS is defense against omitted predicates, not a sandbox for arbitrary SQL
executed with the trusted app login. The broker ACL remains independent. Export,
platform-wide audited operations, and live identity-provider validation require
their own evidence before their requirements can be marked verified.

The named criteria passed in the hosted
[tenant isolation baseline](../evidence/tenant-isolation-baseline.md), including
real PostgreSQL and DynamoDB Local. No platform-wide isolation claim follows.
