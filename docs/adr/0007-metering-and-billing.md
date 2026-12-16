# ADR-0007: Metering and Billing Reconciliation

- Status: Proposed
- Date: 2026-12-07
- Requirements: FR-005, FR-006, FR-007, ER-001 through ER-004

## Decision

Associate accepted telemetry with the matching tenant, charger, connector,
and session time window. Meter after DynamoDB acceptance but before broker
acknowledgement. On redelivery, apply the persisted original reading even when
the hot-storage write is a duplicate. PostgreSQL records one metering decision
per session/message and locks the session while changing its checkpoint.

The first reading establishes a baseline. A newer boot establishes a new
baseline without bridging the reset. Stale sequence, older boot, and regressed
counters do not increment energy or replace the baseline. Freeze the chosen
tariff version and its terms with session start. Session charges are immutable
once calculated against a stopped session and its meter. Use integer watt-hours
and minor currency units; round half up once per session, then add any fixed fee.

Platform usage is separate from operator charging revenue. Reconcile usage to
immutable session events and write one immutable invoice per tenant and closed
UTC period. Regeneration returns the stored invoice. Record DynamoDB transaction
item counts from the hosted session fixture separately from modeled billable
capacity, rates, and realized costs.

## Acceptance Criteria

- Golden fixtures cover duplicates, stale deliveries, resets, exact integer
  charges, and a tariff edit during a session without changing its snapshot.
- Concurrent metering and charge finalization do not change a finalized charge.
- Reconcile invoice event counts and return an identical invoice on retry.
- Record actual writes from one hosted session and identify assumptions in any
  cost extrapolation.

## Limitations and Follow-up

The semester fixture does not settle payments, generate tax documents, or
certify utility meters. Missing telemetry is not imputed. Late readings after
charge finalization require separately audited correction, not mutation.

The [billing baseline](../evidence/billing-reconciliation-baseline.md) records
golden fixture reconciliation and observed request counts. The concurrent
metering-versus-charge finalization criterion still needs a real database drill.
