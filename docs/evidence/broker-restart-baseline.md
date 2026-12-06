# Broker Restart Baseline

Status: **Measured.**

## Hosted Result

[MQTT durability run 47707463551](https://github.com/muhammadali182-q/herbie/actions/runs/47707463551)
passed the [broker restart job](https://github.com/muhammadali182-q/herbie/actions/runs/47707463551/job/146265190061)
at commit `715688e001e2f6bd1fed7bbf5538cef5a438444f`. The environment was
GitHub-hosted `ubuntu-26.04` (image `20261129.15.1`) with Compose RabbitMQ
4.1.4 and DynamoDB Local 2.6.1. The
[`broker-restart-result`](https://github.com/muhammadali182-q/herbie/actions/runs/47707463551/artifacts/16010789814)
artifact contains `herbie-broker-restart.json`.

The broker exited with code `137` after `SIGKILL`. Ready depth was `3 -> 3 -> 0`
before the kill, after restart and after drain, with zero unacknowledged
messages at all three checkpoints. The QoS 1 PUBACK IDs matched these durable
event IDs exactly, with one row per ID:

- `d4ee9630-82a2-5e00-ab79-9d8010ae96af`
- `ac20e640-fe7a-5b72-88ae-8d62a87cc604`
- `d7c6da70-b0cd-50f6-9d64-42a46d1fa51a`

From the kill request, restoring the ready backlog took 8.303 s; confirmed
drain and ID reconciliation took 13.286 s from that same request.

## Reproduction

The [MQTT durability evidence workflow](../../.github/workflows/mqtt-durability-evidence.yml)
starts an isolated RabbitMQ and DynamoDB Local project. It uses the normal
telemetry worker to declare the durable classic queue for a registered device,
then stops the worker. With no consumer running, three authenticated MQTT QoS 1
events must be acknowledged and ready in the queue, with no durable telemetry
records yet. The drill sends `SIGKILL` to the broker container, confirms it
exited, then starts the same container with the same named data volume.

The same ready depth must be observed before the normal worker starts again.
The worker must drain the queue and a consistent DynamoDB Local read must match
the exact acknowledged message IDs, with no missing or duplicate event records.
The `broker-restart-result` JSON records ready, unacknowledged and consumer counts
before the kill, after restart and after drain. It measures elapsed time from
the kill request to the restored backlog, and from the same point to confirmed
drain and reconciliation.

This is a single-node process restart on the same local volume, not a claim
about duplicate delivery, disk or host loss, HA, cloud failover, or a production
recovery objective.
