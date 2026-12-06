# Presentation Outline

1. **Problem and scope:** Multi-operator EV fleets, safe power limits, and
   tenant-specific prices. Separate the semester demonstrator from production.
2. **Architecture:** Show API, command and telemetry workers, PostgreSQL,
   DynamoDB, and archive ownership. Explain the trusted tenant boundary.
3. **Demo:** Follow the [clean-stack script](demo.md) from device telemetry to
   the operator view, versioned power ACK, charge, and repeatable invoice.
4. **Correctness and failures:** Show only evidence with a fixed SHA and run.
   Distinguish broker ACK, store acceptance, and archive reconciliation.
5. **Cloud and economics:** Compare profiles, reproduce modeled costs from
   disclosed inputs, and call out measurements and missing approvals.
6. **Lifecycle and next work:** Restore, rollback, offboarding, and the gaps
   still listed in [traceability](../product/traceability.md).
