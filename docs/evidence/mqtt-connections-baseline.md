# MQTT Connections Baseline Evidence

**Status: Planned.** No hosted run or result has been recorded.

## Verification

From a checkout with the workflow available on the default branch:

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=connections
```

The workflow checks out the selected SHA on `ubuntu-24.04`. Before the workflow
is on the default branch, only a push to `test/mqtt-load-evidence` can trigger
its bounded `smoke` profile on that SHA. Smoke is not connection-scale evidence.
Download the `mqtt-load-connections-<sha>-<attempt>` artifact from the hosted
run. Record the run URL, commit and runner image with any reported result.

### Local Linux setup for all profiles

Use a disposable Linux host with Docker Engine on `/var/run/docker.sock`,
Compose v2, Python 3.12 and uv 0.11.26. Free the Compose loopback ports first.
Run from the repository root with fresh volumes for `herbie-mqtt-load`:

```bash
uv sync --frozen --all-groups
export RABBITMQ_DEFAULT_USER=herbie RABBITMQ_DEFAULT_PASS=local_only
docker --host unix:///var/run/docker.sock compose --env-file /dev/null \
  -p herbie-mqtt-load up --detach --wait --wait-timeout 90 rabbitmq dynamodb
ulimit -Sn 8192  # If permitted; the harness records the actual descriptor budget.
export HERBIE_RUN_MQTT_LOAD_EVIDENCE=1
export HERBIE_MQTT_LOAD_EVIDENCE_DIR="$(mktemp -d)"
HERBIE_MQTT_LOAD_PROFILE=connections uv run --no-sync pytest -m system --no-cov -q -s \
  backend/tests/system/test_mqtt_load_evidence.py
```

After any profile, including a failed run, remove only the experiment stack:

```bash
docker --host unix:///var/run/docker.sock compose --env-file /dev/null \
  -p herbie-mqtt-load down --volumes --remove-orphans
```

## Evidence Boundary

QR-001 targets 2,000 deterministic identities across three tenants (667, 667,
666). The harness measures successful MQTT 5 CONNACKs, client-observed session
overlap and a common 30-second hold. Each session counted as held must return a
PINGRESP for a request sent after the hold, without reconnecting. The artifact
separates the requested identities and held sessions from the generator's file
descriptor budget, observed errors, CPU time and peak RSS. It also records
connect latency p50/p95/p99 and Docker broker CPU and memory samples. A partial
hold is not 2,000 concurrent connections or proof of a broker ceiling.

This profile uses async clean sessions on one loopback broker, one disposable
connect-only principal, and no telemetry or subscriptions. It does not prove
individual ACLs, throughput, persistent sessions, TLS, production capacity or
high availability. Per-device ACL evidence is separate in the
[MQTT ingestion baseline](mqtt-ingestion-baseline.md).
