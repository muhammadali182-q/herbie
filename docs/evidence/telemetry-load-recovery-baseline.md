# Telemetry Load Recovery Baseline Evidence

**Status: Planned.** No hosted run or result has been recorded.

## Verification

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=recovery
```

Full hosted runs require the workflow on the default branch. With the
[local Linux setup and cleanup](mqtt-connections-baseline.md#local-linux-setup-for-all-profiles):

```bash
HERBIE_MQTT_LOAD_PROFILE=recovery uv run --no-sync pytest -m system --no-cov -q -s \
  backend/tests/system/test_mqtt_load_evidence.py
```

## Evidence Boundary

The QR-005 worker drill schedules 200 offers per second for 120 seconds. At the
midpoint it sends SIGKILL to the sole telemetry worker and keeps publishing.
After at least ten seconds without the process, it starts the same worker role
against the same queues and table. Measure the worker exit, consumer readiness,
first replacement acceptance, outage-cohort acceptance and final queue drain
separately. The `mqtt-load-recovery-<sha>-<attempt>` artifact has the timestamps,
queue samples, transport outcomes and final key reconciliation.

A separate replay of a pre-fault, strongly read event is not an offered-rate
slot. Require the replay PUBACK, an observed application duplicate receipt for
that ID, and one durable row with the unchanged ingress timestamp. Report other
application duplicate receipts only as observed. An abrupt kill can lose an
acceptance log even if the event was committed; missing receipts are reported
separately from durable loss. This drill does not kill the broker or store,
prove commit-before-ACK timing for arbitrary deliveries, exercise API or
replica failover, or establish an uptime guarantee.
