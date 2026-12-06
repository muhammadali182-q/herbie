# Sustained Telemetry Baseline Evidence

**Status: Planned.** No hosted run or result has been recorded.

## Verification

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=sustained
```

Full hosted runs require the workflow on the default branch. With the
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
