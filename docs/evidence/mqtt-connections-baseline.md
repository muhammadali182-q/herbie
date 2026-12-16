# MQTT Connections Baseline Evidence

Status: **Measured.**

## Hosted Result

[MQTT load run 47708655020](https://github.com/muhammadali182-q/herbie/actions/runs/47708655020)
passed at commit `b25509c00b37e392956591f3260870b0cf3417a2` on GitHub-hosted
`ubuntu-24.04` x64 (image `20261129.29.1`), with Compose RabbitMQ 4.1.4 on
loopback. See `summary.json` in the
[`mqtt-load-connections-b25509c00b37e392956591f3260870b0cf3417a2-1`](https://github.com/muhammadali182-q/herbie/actions/runs/47708655020/artifacts/16011903621)
artifact.

All 2,000 MQTT 5 connections received a successful CONNACK and overlapped for
the same 30-second hold, verified by post-hold PINGRESP without reconnecting.
The three tenants held 667, 667 and 666 connections. Connect times were 43.10,
61.40 and 84.72 ms at p50, p95 and p99 respectively. Samples with 2,000 active
clients reported 178.4 to 183.5 MiB of Docker container memory usage, not exact
RabbitMQ process RSS or per-connection memory.

## Verification

From a checkout with the workflow available on the default branch:

```bash
gh workflow run mqtt-load-evidence.yml --ref main -f profile=connections
```

The workflow checks out the selected SHA on `ubuntu-24.04`. The
`test/mqtt-load-evidence` push path runs the bounded `smoke` profile, which is
not connection-scale evidence. For a rerun, download the hosted
`mqtt-load-connections-<sha>-<attempt>` artifact and record the run URL, commit
and runner image.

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
