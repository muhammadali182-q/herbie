# ADR-0005: Session State and Command Delivery

- Status: Proposed
- Date: 2026-12-07
- Requirements: FR-003, FR-009, QR-005

## Decision

PostgreSQL owns session authorization, transitions, connector occupancy, and
immutable transition events. An administrator starts an active session and
ends it as stopped. A stop revokes authorization immediately; the connector
cannot be reused until outstanding power commands have been acknowledged and
applied power is zero. The API requires a caller-scoped idempotency key and
rejects reuse for a different request. Store the original successful response
in the transition transaction so retries do not reapply the transition.

Persist stable command IDs, connector versions, expiry, and power targets
with the session/allocation work. Publish from the outbox with broker confirms.
The exact authenticated device ACK arrives on the existing control queue.
Match route identity, command ID, connector and current version before changing
state. Commit before ACK; redelivery of an already recorded response has no
additional effect. A restart never infers delivery from publication alone.

## Acceptance Criteria

- Replayed and concurrent starts create at most one active session per
  connector. Stop is idempotent with the original idempotency key.
- A known device receives a domain command and its ACK advances the matching
  version. Another device, expired ACK, or stale version cannot advance it.
- Worker death after commit and before broker ACK redelivers without applying
  another transition or reusing released capacity twice.

## Limitations and Follow-up

The backend authorizes a session; it does not infer that a physical charger
applied a limit until a versioned ACK. Unresponsive devices retain their
reservation. Live hardware safety, long-running failure under load, and
high availability require separate verification.

The [session baseline](../evidence/sessions-and-allocation-baseline.md) covers
concurrent replay and a broker-backed command and redelivery. A real-service
expiry boundary and broader command concurrency are still unverified.
