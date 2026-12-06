# Telemetry Load Recovery Baseline Evidence

Status: **Measured.**

## Hosted Result

[MQTT load run 47708654936](https://github.com/muhammadali182-q/herbie/actions/runs/47708654936)
passed at commit `b25509c00b37e392956591f3260870b0cf3417a2` on GitHub-hosted
`ubuntu-24.04` x64 (image `20261129.29.1`), with Compose RabbitMQ 4.1.4 and
DynamoDB Local 2.6.1. The
[`mqtt-load-recovery-b25509c00b37e392956591f3260870b0cf3417a2-1`](https://github.com/muhammadali182-q/herbie/actions/runs/47708654936/artifacts/16012157265)
artifact contains `summary.json` and `recovery-offers.jsonl`.

At 200 offered events/s for 120 s, all 24,000 offers received PUBACKs and
reconciled to 24,000 durable events with zero duplicate durable rows. Worker
logs showed seven duplicate deliveries and no accepted receipt for six
durable events.

Worker exit to replacement consumer readiness took 10.758 s. All 2,150
events offered during that outage received PUBACKs during the outage and were
later durably reconciled. Final queue drain was confirmed 49.724 s after the
offer window ended.

## Verification

To dispatch manually when the workflow is available on the default branch:

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=recovery
```

With the [local Linux setup and cleanup](mqtt-connections-baseline.md#local-linux-setup-for-all-profiles):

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
replica failover, or establish an uptime guarantee. This 120-second fault
workload is not peak or sustained throughput evidence.
