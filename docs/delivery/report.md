# Semester Delivery Report

## Executive Summary

H.E.R.B.I.E. is a tenant-scoped EV charging demonstrator. It separates fleet
and charging state in PostgreSQL, hot telemetry in DynamoDB, and canonical
archives in S3-compatible storage. A private operator dashboard reads the
same authorized API. See the [architecture](../architecture/overview.md) and
[requirements](../product/requirements.md).

## Evidence Index

| Area | Evidence and boundary |
|---|---|
| MQTT and storage | [MQTT baseline](../evidence/mqtt-ingestion-baseline.md) and [storage baseline](../evidence/telemetry-storage-baseline.md); one-node emulator and adapter evidence, not HA |
| Tenant control plane | [Hosted PostgreSQL and DynamoDB Local negative matrix](../evidence/tenant-isolation-baseline.md); no export or live IdP verification |
| Operator dashboard | [Tenant-aware component cases and clean-stack proxy check](../evidence/dashboard-baseline.md); no rendered browser Compose result |
| Sessions and power | [Generated capacity properties, concurrent replay and hosted control round trip](../evidence/sessions-and-allocation-baseline.md); multi-connector concurrency and expiry gaps remain |
| Metering, billing, and economics | [Billing reconciliation](../evidence/billing-reconciliation-baseline.md) and [economic model](../product/economic-model.md); no provider bill or real payment |
| Security and resilience | [Mutual TLS](../evidence/tls-baseline.md), [broker restart](../evidence/broker-restart-baseline.md), and [worker recovery under load](../evidence/telemetry-load-recovery-baseline.md) are separate experiments |
| Load and isolation | [Connections](../evidence/mqtt-connections-baseline.md), [sustained](../evidence/telemetry-sustained-baseline.md), [peak](../evidence/telemetry-peak-baseline.md), [authorization latency](../evidence/authorization-latency-baseline.md), and [hot tenant](../evidence/hot-tenant-baseline.md) |
| Operations and evolution | [Restore](../evidence/restore-drill-baseline.md), [observability](../evidence/observability-drill-baseline.md), and [upgrade compatibility](../evidence/upgrade-compatibility-baseline.md) |
| Cloud evaluation | [AWS demo blocker](../evidence/aws-demo-deployment-baseline.md); no deployment, elasticity, or availability claim |

Report numbers only from a named environment, commit, hosted run and raw
artifact. The [traceability table](../product/traceability.md) is authoritative
for acceptance status. No closed payment, live OIDC, offboarding, or annual
availability result is inferred from this demonstrator.

## Reproduction And Handoff

Run the [demo](demo.md) from a clean Docker-enabled checkout. The
[operations runbook](../runbooks/operations.md) defines operational ownership,
rollback, incident, restore, and lifecycle actions. Keep original records and
review deletion plans. AWS work requires an approved account, region, role,
budget, and operator access before any apply.

The [clean-stack run](../evidence/clean-stack-demo-baseline.md) verified the
synthetic charging workflow and removed the disposable services. The integrated
candidate has been merged into `main`, with additional API readiness checks,
per-tenant rate limiting, maintenance-window enforcement, and interactive
operator and driver workflows verified locally. AWS validation remains offline
only, and sustained, peak, and hot-tenant runs remain partial without
establishing production service-level targets.
