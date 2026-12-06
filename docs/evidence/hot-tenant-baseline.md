# Hot Tenant Baseline Evidence

**Status: Planned.** No hosted run or result has been recorded.

## Verification

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=hot-tenant
```

Full hosted runs require the workflow on the default branch. With the
[local Linux setup and cleanup](mqtt-connections-baseline.md#local-linux-setup-for-all-profiles):

```bash
HERBIE_MQTT_LOAD_PROFILE=hot-tenant uv run --no-sync pytest -m system --no-cov -q -s \
  backend/tests/system/test_mqtt_load_evidence.py
```

## Evidence Boundary

The QR-006 performance experiment pairs two 120-second arms on the same runner
with the same deterministic control IDs and schedule. The first offers 20
control events per second. The second keeps 20 control events per second and
adds 180 hot-tenant events per second. The arms use separate DynamoDB Local
tables and require drained, empty queues between them. A third tenant's
publishers connect in both arms but do not publish.

Use `summary.json`, `control-only-offers.jsonl` and `with-hot-offers.jsonl` in
`mqtt-load-hot-tenant-<sha>-<attempt>`. Compare the control tenant's observed
rates, errors, durable counts and p50/p95/p99 across the pair. During the hot
arm a separate connection tests a hot principal publishing to an exact control
route. It requires an explicit MQTT 5 authorization denial, and the store
scan must reconcile expected tenant/device keys without an unexpected event.
A silent disconnect or timeout is not affirmative denial evidence.

Each tenant's publishers share one synthetic principal with an exact route
allowlist. The probe is scoped to that broker rule, not individual charger ACLs,
tenant read authorization, API isolation, an AWS noisy-neighbor bound or a
statistically replicated performance comparison.
