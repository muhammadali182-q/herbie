# Peak Telemetry Baseline Evidence

**Status: Planned.** No hosted run or result has been recorded.

## Verification

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=peak
```

Full hosted runs require the workflow on the default branch. With the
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
