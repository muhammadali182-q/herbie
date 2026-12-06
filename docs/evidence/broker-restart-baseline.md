# Broker Restart Baseline

Status: **Planned.** No hosted result or recovery time has been recorded.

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

Record the implementation commit, hosted run and job links, counts, and recovery
times once verified. This is a single-node process restart on the same local
volume, not a claim about duplicate delivery, disk or host loss, HA, cloud
failover, or a production recovery objective.
