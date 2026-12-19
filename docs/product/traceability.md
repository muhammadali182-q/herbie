# Requirements Traceability

Status values include `Planned`, `Implemented`, `Verified`, `Partially verified`,
`Deferred`, and `Out of scope`. A status applies only to the stated boundary;
component evidence does not verify an unfinished parent requirement.

| Requirement | Design owner | Planned implementation | Planned verification | Status and evidence |
|---|---|---|---|---|
| FR-001 Tenant isolation | ADR-0003, ADR-0008 | Identity-derived tenant context, PostgreSQL RLS, scoped data keys, broker ACLs | API, repository, database, export, and MQTT negative tests | Implemented and verified for [PostgreSQL + API negative matrix][tenant-evidence] and [exact MQTT topic denial][mqtt-evidence]. Export and live IdP validation remain planned. |
| FR-002 Tenant configuration | ADR-0008 | Tenant, site, charger, tariff, maintenance, and alert configuration | Three-tenant end-to-end scenario | Implemented and verified for [PostgreSQL + API negative matrix][tenant-evidence] with independently editable fleet, tariffs, site policies, active maintenance-window enforcement on session start, and tenant fault/offline alert detection. |
| FR-003 Sessions | ADR-0005 | Transactional session state machine and idempotency keys | Unit, concurrency, duplicate, and end-to-end tests | Implemented and verified for [synthetic session starts, stops and concurrent start replay][session-evidence]. |
| FR-004 Power allocation | ADR-0006 | Integer weighted max-min allocation with serialized site decisions | Property and concurrent command tests | Partially verified: [generated cap properties and one hosted applied/released limit][session-evidence]. Concurrent real multi-connector transitions remain planned. |
| FR-005 Telemetry and metering | ADR-0002, ADR-0003, ADR-0004, ADR-0007 | Versioned MQTT messages, conditional inserts, monotonic meter checkpoints | Duplicate, stale, reset, and ordering fixtures | Implemented and verified for [MQTT transport and archive][mqtt-evidence], [duplicate and stale meter fixtures][billing-evidence], and [live emulator session metering][demo-evidence]. No real charger calibration. |
| FR-006 Session charges | ADR-0007 | Immutable tariff versions and integer currency calculation | Golden billing fixtures | Implemented and verified for [integer fixture charges and tariff snapshots][billing-evidence]. Concurrent finalization evidence is pending. |
| FR-007 Platform invoices | ADR-0007 | Unique period invoice and reconciled usage counters | Repeated generation and reconciliation tests | Implemented and verified for [synthetic period reconciliation and identical invoice reissue][billing-evidence]. No payment or tax documents. |
| FR-008 Dashboard | Dashboard and tenancy architecture | Responsive operator dashboard over tenant-scoped API | Browser workflow and cross-tenant tests | Verified for [local-profile component and hosted HTTP proxy workflows][dashboard-evidence] plus interactive operator, driver, export, and platform health component tests. Rendered browser Compose layout and live IdP remain unverified. |
| FR-009 Commands | ADR-0002, ADR-0005 | Transactional outbox and versioned commands | Crash, duplicate, expiry, and stale-version tests | Verified for [the local command round trip, version denial and redelivery][session-evidence]. Hosted expiry boundary and real hardware behavior remain unverified. |
| FR-010 Offboarding | Lifecycle runbook | Export, final invoice, revoke, delete, retention report | Synthetic tenant EOL drill | Partially implemented: admin-only RLS-scoped JSON export (`/export`) and final invoicing are implemented and unit-tested; automated revocation, deletion, and full EOL drill remain planned. |
| QR-001 Charger representation | Performance plan | Deterministic distributed simulator | Identity-count, concurrent-connection, and generator-limit evidence | Verified for [2,000 concurrent clients across three tenants][connections-evidence] held for 30 seconds on one hosted broker. This is not throughput evidence. |
| QR-002 Baseline rate | Performance plan | Instrumented MQTT workload | 200 messages/second for at least 30 minutes | Partially verified: [30-minute trial][sustained-evidence] offered 199.94/s; DynamoDB Local reconciliation timed out. |
| QR-003 Peak rate | Performance plan | Instrumented MQTT workload | 1,000 messages/second for at least five minutes or measured limit | Partially verified: [five-minute trial][peak-evidence] offered 997.71/s; drain and durable reconciliation did not complete. |
| QR-004 Authorization latency | Performance plan | Instrumented authorization path | p50, p95, p99, and errors under declared normal load | Verified for [bounded synthetic ASGI and PostgreSQL workload][latency-evidence]; no network or AWS latency claim. |
| QR-005 Resilience | Deployment architecture | Replicated stateless processes and at-least-once work | Forced process termination under load | Verified for [worker termination under bounded load][recovery-evidence] and [broker restart][restart-evidence] separately. API replica recovery and HA remain planned; no exactly-once delivery claim. |
| QR-006 Noisy neighbor | Tenancy architecture | Quotas, bounded workers, separate control and telemetry work | Hot-tenant paired control experiment | Partially verified: [control latency changed under hot load][hot-evidence] and per-tenant API token-bucket rate limiting (`429`) is unit-tested; hosted target offers and explicit broker ACL denial under load remain incomplete. |
| QR-007 Observability | Operations architecture | Structured logs, metrics, health, dashboards, alerts | Alert and incident drill | Partially verified: [hosted local denial signal and response][observability-evidence], database-backed `/health/ready` probe, and tenant `/alerts` endpoint are verified locally. Cloud alerting and retention remain unverified. |
| QR-008 Deployment | ADR-0009 | Docker definitions and operator-reviewed Terraform profiles | Fresh deploy and destroy run | Planned; profiles implemented, but AWS apply, smoke, destroy, and residual-resource evidence are blocked by missing tools and approved AWS access |
| QR-009 Evolution | Upgrade runbook | Versioned contracts and expand-migrate-contract changes | N/N+1 compatibility and rollback | Partially verified: [schema expansion during a synthetic session and older-shape SQL][upgrade-evidence]. No old binary rollback. |
| QR-010 Restore | ADR-0009, operations runbook | Database backup and isolated restore | Restore and record reconciliation | Verified for [isolated same-cluster logical PostgreSQL restore][restore-evidence]. RDS, other stores and PITR remain planned. |
| QR-011 Security | ADR-0002, ADR-0008, ADR-0009 | TLS, secrets, least privilege, validation, audit | Secret, dependency, authorization, and configuration scans | Partially verified: [local mTLS and exact ACLs][tls-evidence], secrets scan and database role checks. AWS TLS, live IdP and full threat model remain planned. |
| QR-012 Elasticity | ADR-0009 | Queue-age-driven worker scaling in target profile | Scale timeline and task-hour comparison | Planned; fixed Terraform task counts are not elasticity |
| ER-001 to ER-004 Economics | [Economic model](economic-model.md) | Declared assumptions and formulas | Recalculation and actual-versus-model review | Model includes [observed emulator transaction item counts][billing-evidence]; regional price inputs and measured cloud costs and task-hours remain pending. |
| LC-001 to LC-003 Lifecycle | Operations runbook and final report | Responsibility, incident, upgrade, offboarding, and teardown procedures | Timed operational drills | Partially verified: local incident, schema expansion, restore, and Compose teardown observed. Binary rollback, offboarding, and AWS drills remain planned. |

## Verified Telemetry Components

| Component | Status | Evidence boundary |
|---|---|---|
| Strict telemetry contract and trusted identity boundary | Verified | Unit and service tests reject malformed, mismatched, stale, conflicting, and future-skewed input; no broker ACL claim |
| Deterministic simulator | Verified | Stable multi-tenant logical publications, expected energy vectors, MQTT client IDs, pacing, reconnects, and PUBACK accounting; no connection-scale or throughput claim |
| DynamoDB adapter | Verified | Moto-backed transaction, ordering, replay, TTL-configuration, and bootstrap tests; no DynamoDB Local or AWS claim |
| S3 adapter | Verified | Moto-backed immutable encrypted writes, checksum retry, and public-access configuration tests; no MinIO or AWS claim |
| Archive outbox and canonical batching | Verified | Atomic archive-pending state and deterministic gzip NDJSON flushing; runtime scheduling and global exactly-once membership are not claimed |

The fixed implementation baseline is commit [`8dccb85`][storage-commit]. Hosted
verification is GitHub Actions run [`45566373644`][storage-ci]. See the
[telemetry storage evidence][telemetry-evidence] for the adapter scope.

## CLO Mapping

| Deliverable | CLO | Traceable project evidence |
|---|---|---|
| D1 Problem, feasibility, architecture | CLO-3 primary, CLO-2 supporting | Original PDF plus the assumption review and updated architecture decisions |
| D2 Technical design, elasticity, economics | CLO-2 primary, CLO-3 supporting | ADRs, contracts, workload model, performance plan, and economic model |
| D3 Prototype and demonstration | CLO-4 primary, CLO-2 supporting | Fixed release, automated tests, cloud deployment, raw measurements, and demo script |
| D4 Final lifecycle evaluation | CLO-3 primary, CLO-2 supporting | Final traceability, measured-versus-modeled analysis, operations, evolution, and EOL evidence |

[storage-ci]: https://github.com/muhammadali182-q/herbie/actions/runs/45566373644
[storage-commit]: https://github.com/muhammadali182-q/herbie/commit/8dccb85cfad5788f1ac352a2ea3ffc75c19c62bf
[telemetry-evidence]: ../evidence/telemetry-storage-baseline.md
[mqtt-evidence]: ../evidence/mqtt-ingestion-baseline.md
[tenant-evidence]: ../evidence/tenant-isolation-baseline.md
[session-evidence]: ../evidence/sessions-and-allocation-baseline.md
[billing-evidence]: ../evidence/billing-reconciliation-baseline.md
[dashboard-evidence]: ../evidence/dashboard-baseline.md
[demo-evidence]: ../evidence/clean-stack-demo-baseline.md
[connections-evidence]: ../evidence/mqtt-connections-baseline.md
[sustained-evidence]: ../evidence/telemetry-sustained-baseline.md
[peak-evidence]: ../evidence/telemetry-peak-baseline.md
[latency-evidence]: ../evidence/authorization-latency-baseline.md
[recovery-evidence]: ../evidence/telemetry-load-recovery-baseline.md
[restart-evidence]: ../evidence/broker-restart-baseline.md
[hot-evidence]: ../evidence/hot-tenant-baseline.md
[observability-evidence]: ../evidence/observability-drill-baseline.md
[upgrade-evidence]: ../evidence/upgrade-compatibility-baseline.md
[restore-evidence]: ../evidence/restore-drill-baseline.md
[tls-evidence]: ../evidence/tls-baseline.md
