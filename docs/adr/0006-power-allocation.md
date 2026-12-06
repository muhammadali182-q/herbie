# ADR-0006: Integer Site Power Allocation

- Status: Proposed
- Date: 2026-12-07
- Requirements: FR-004, FR-009

## Decision

Compute weighted max-min targets with exact ratios and deterministic whole
watt rounding. Each target is capped by connector capacity; each charger and
site have aggregate limits. Lock the PostgreSQL site row when sessions,
allocations, or command acknowledgements change. Fleet reconfiguration must
not reduce a bound below existing reservations or move an occupied charger.

A connector may have one unacknowledged command. Reserve the greater of the
acknowledged limit and the outstanding target. Plan decreases before increases;
do not spend the released watts until the decrease is acknowledged. Expiry is
not a release: absence of an ACK does not prove a device applied a decrease or
failed to apply an increase. Reject stale or mismatched versions.

## Acceptance Criteria

- Generated/property cases never exceed any connector, charger, or site cap.
- Concurrent decisions preserve caps for the acknowledged and outstanding
  limits together, including asymmetric increases and decreases.
- Duplicate, expired, and stale responses cannot release capacity incorrectly.

## Limitations and Follow-up

The demonstrated bound is for limits sent and acknowledged by protocol-compliant
devices, not physical measurements. Recovery of a reservation after expiry
requires separately established device state. Fleet operations and sites with
unreachable devices can therefore remain blocked rather than oversubscribing.

The [session baseline](../evidence/sessions-and-allocation-baseline.md) covers
generated cap properties and one applied/released limit. Multi-connector
concurrent application of decreases and increases in PostgreSQL is unverified.
