# Peak Telemetry Baseline Evidence

**Status: Partially verified.** The attempted target did not pass.

At commit
[`b25509c00b37e392956591f3260870b0cf3417a2`](https://github.com/muhammadali182-q/herbie/commit/b25509c00b37e392956591f3260870b0cf3417a2),
[hosted run `47708655778`](https://github.com/muhammadali182-q/herbie/actions/runs/47708655778)
scheduled 300,000 events in 300 seconds, offered 299,312 (997.71/s), and
received 299,312 successful PUBACKs. The worker logged 267,887 accepted receipts
by the end of observation. Post-load drain did not complete, and durable
reconciliation and some latency populations were unavailable. These are
observations from one failed trial, not a sustainable ingestion limit or an
event-loss count. The run's `mqtt-load-peak-*` artifact contains raw results.

## Verification

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=peak
```

The `evidence/mqtt-load-peak` branch also triggers the isolated peak run. With the
[local Linux setup and cleanup](mqtt-connections-baseline.md#local-linux-setup-for-all-profiles):

```bash
HERBIE_MQTT_LOAD_PROFILE=peak uv run --no-sync pytest -m system --no-cov -q -s \
  backend/tests/system/test_mqtt_load_evidence.py
```

## Evidence Boundary

QR-003 attempts 1,000 offered QoS 1 events per second for 300 seconds (300,000
scheduled) in 50 ms pacing buckets. The 96 synthetic publishers, tenant topic
allowlists and store boundary match the sustained profile. This measures one
GitHub-hosted runner and one isolated RabbitMQ and DynamoDB Local stack, not AWS
capacity or the result of a 1,000-per-second production load.

Use `summary.json` and `peak-offers.jsonl` from
`mqtt-load-peak-<sha>-<attempt>`. If the target is incomplete, report the actual
duration and offers, in-window PUBACK and worker receipt rates, queue trend,
drain outcome, durable matches, and observed errors or generator backpressure.
Report only the measured rates at this attempt, not an extrapolated capacity
ceiling. A final durable count after drain does not prove the same ingestion
rate during the five-minute window. An incomplete scan cannot establish loss.
