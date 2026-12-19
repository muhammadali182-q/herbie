# Changelog

All notable user-visible changes to H.E.R.B.I.E. are documented here. The
format follows Keep a Changelog, and the project intends to use semantic
versioning once releases begin.

## [Unreleased]

### Added

- Canonical project scope, requirements, architecture, and delivery plan.
- Requirements traceability and an engineering decision journal.
- An auditable review of the Assignment 1 workload and cost assumptions.
- Reproducible API, worker, local service, CI, and operator-console foundations.
- A strict v1 telemetry envelope, trusted topic parser, idempotent ingestion
  core, and deterministic multi-tenant simulator.
- Transactional DynamoDB telemetry persistence with replay, boot, sequence,
  latest-state, TTL, and archive-pending records.
- Deterministic canonical gzip NDJSON archive batches and immutable encrypted
  S3 writes with checksum-verified retries.
- A manual-ack RabbitMQ telemetry consumer with classic demo queues, bounded
  prefetch, delayed storage retries, dead lettering, and a separate singleton
  archive-worker role.
- Deterministic Paho MQTT 5/3.1.1 simulator publishing with one stable client ID
  per selected charger, QoS 1 PUBACK accounting, TLS configuration, bounded
  reconnect backoff, and synchronized or seeded-jitter reporting modes.
- PostgreSQL tenant and fleet migrations, active-membership authorization,
  scoped fleet and tariff APIs, and fleet-filtered latest telemetry reads.
- Operator console reads for authorized sites, chargers, tariffs, and latest
  telemetry, with pagination and request isolation on tenant changes.
- Idempotent charging sessions, serialized power reservations, and versioned
  device commands and acknowledgements on a separate durable queue.
- Session metering from accepted telemetry, immutable tariff snapshots and
  charges, and repeatable platform invoices reconciled to transition events.
- Operator-reviewed Terraform demo and prod-like profiles, with deployment,
  rollback, restore, offboarding, and teardown procedures.
- Hosted evidence harnesses for TLS, broker recovery, load and operations, and
  an isolated clean-stack demo covering the charging and billing workflow.
- Database connectivity check in `/health/ready`, per-tenant token-bucket rate
  limiting (`429`), active site maintenance-window enforcement on session start,
  and configurable platform session invoice rate.
- Server-side tenant fault and offline alert detection (`/alerts`), admin-only
  RLS-scoped tenant JSON export (`/export`), and API request/latency metrics
  (`/api/v1/metrics`).
- Separate Operator, EV Driver, and Platform Ops web portals with topbar
  switching, interactive fleet/session/billing actions, and unified analytics
  dashboard styling.

[Unreleased]: https://github.com/muhammadali182-q/herbie/compare/main...HEAD
