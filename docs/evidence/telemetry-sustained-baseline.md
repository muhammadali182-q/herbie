# Sustained Telemetry Baseline Evidence

**Status: Partially verified.** The exact target and durable reconciliation did
not pass.

At commit
[`b25509c00b37e392956591f3260870b0cf3417a2`](https://github.com/muhammadali182-q/herbie/commit/b25509c00b37e392956591f3260870b0cf3417a2),
[hosted run `47708655662`](https://github.com/muhammadali182-q/herbie/actions/runs/47708655662)
scheduled 360,000 events over 1,800 seconds. The generator missed 106 slots
and offered 359,894 events (199.94/s); all received a positive MQTT PUBACK
and ultimately a worker acceptance receipt. The worker recorded 168.59
acceptances/s within the offer window, with the remainder after it ended.
The independent DynamoDB Local read timed out before the first scan page.
Durable reconciliation and derived queue-age/latency samples are incomplete;
the scan does not demonstrate lost events or zero durable rows. Raw results
are in the run's `mqtt-load-sustained-*` artifact.

## Verification

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=sustained
```

The `evidence/mqtt-load-sustained` branch also triggers the isolated hosted run. With the
[local Linux setup and cleanup](mqtt-connections-baseline.md#local-linux-setup-for-all-profiles),
the equivalent harness command is:

```bash
HERBIE_MQTT_LOAD_PROFILE=sustained uv run --no-sync pytest -m system --no-cov -q -s \
  backend/tests/system/test_mqtt_load_evidence.py
```

## Evidence Boundary

QR-002 targets 200 offered QoS 1 events per second for 1,800 seconds (360,000
scheduled). The harness uses 96 synthetic publishers across three tenants and
50 ms pacing buckets. An offer is a PUBLISH handed to a live client transport,
not a broker acknowledgement. Missed slots are not sent late or counted.
Each tenant has one disposable principal with an exact route allowlist, not
one ACL per charger. Only the local telemetry worker and DynamoDB Local are
in the write path, not billing, archival or a cloud-managed service.

The `mqtt-load-sustained-<sha>-<attempt>` artifact contains `summary.json` and
`sustained-offers.jsonl`. It separates actual offers, positive MQTT PUBACKs,
worker acceptance log receipts and reconciled durable `EVENT` rows. One-second
counts distinguish throughput during load from completion during drain. Report
errors, unmatched IDs, p50/p95/p99, main/retry/dead queue gauges and sampled
Docker broker CPU and container memory (not process RSS). The queue-age proxy
is offer to the worker ingress timestamp in a stored row, which includes
transport and dispatch; it is not oldest-message age. A partial schedule,
missing metrics or incomplete reconciliation does not establish the target.
