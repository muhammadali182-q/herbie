# Hot Tenant Baseline Evidence

Status: **Partial.** The hosted run failed the offered-load and authorization checks.

## Hosted Result

[MQTT load run 47708655383](https://github.com/muhammadali182-q/herbie/actions/runs/47708655383)
ran at commit `b25509c00b37e392956591f3260870b0cf3417a2` on GitHub-hosted
`ubuntu-24.04` x64 (image `20261129.29.1`), with Compose RabbitMQ 4.1.4 and
DynamoDB Local 2.6.1. The
[`mqtt-load-hot-tenant-b25509c00b37e392956591f3260870b0cf3417a2-1`](https://github.com/muhammadali182-q/herbie/actions/runs/47708655383/artifacts/16011904371)
artifact contains `summary.json` and both raw offer files.

In the with-hot arm, 23,997 of 24,000 scheduled events were offered,
PUBACKed and durably reconciled. The scheduler missed three hot-tenant offers;
none of the events actually offered were lost. The hot-to-control probe did
not produce an explicit MQTT 5 authorization denial, so the run does not
establish isolation.

Nearest-rank publish-to-accepted-receipt latency (`accepted_epoch` minus
`offered_epoch`) was calculated for the same 2,400 control events in each of
`control-only-offers.jsonl` and `with-hot-offers.jsonl`:

| Percentile | Control only | With hot tenant | Change |
|---|---:|---:|---:|
| p95 | 11.53 ms | 75.83 ms | +64.30 ms (6.58x) |
| p99 | 16.21 ms | 113.60 ms | +97.39 ms (7.01x) |

These are descriptive observations from the incomplete pair; the report marks
the comparison non-comparable.

## Verification

To dispatch manually when the workflow is available on the default branch:

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=hot-tenant
```

With the [local Linux setup and cleanup](mqtt-connections-baseline.md#local-linux-setup-for-all-profiles):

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
