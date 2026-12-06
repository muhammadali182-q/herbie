"""Hosted single-node RabbitMQ SIGKILL and durable telemetry reconciliation."""

import json
import os
import re
import subprocess
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import boto3
import pytest
from botocore.config import Config
from mypy_boto3_dynamodb import DynamoDBClient
from test_mqtt_ingestion import (
    AWS_ACCESS_KEY,
    AWS_SECRET_KEY,
    DYNAMODB_ENDPOINT,
    ROOT,
    assert_process_running,
    mqtt_publish,
    provision_device,
    queue_state,
    rabbit_api,
    start_worker,
    stop_process,
    wait_until,
    worker_environment,
)

from herbie.telemetry.rabbitmq import TELEMETRY_QUEUE
from herbie.telemetry.topic import DeviceIdentity
from herbie_simulator.scenario import Scenario, generate_scenario

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(
        os.environ.get("HERBIE_RUN_BROKER_RESTART_SYSTEM_TESTS") != "1",
        reason="set HERBIE_RUN_BROKER_RESTART_SYSTEM_TESTS=1 with disposable Compose services",
    ),
]


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", "--host", "unix:///var/run/docker.sock", *args],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=30,
    ).stdout.strip()


def _wait_for_queue(ready: int, *, consumers: int) -> dict[str, int]:
    expected = {"messages_ready": ready, "messages_unacknowledged": 0, "consumers": consumers}
    snapshot: dict[str, int] = {}

    def matches() -> bool:
        queue = queue_state(TELEMETRY_QUEUE)
        assert queue["durable"] is True and queue["type"] == "classic"
        snapshot.update({key: int(queue[key]) for key in expected})
        assert snapshot == expected
        return True

    wait_until(matches, timeout=60, description=f"{TELEMETRY_QUEUE}: {expected}")
    return snapshot


def _stored_event_ids(dynamodb: DynamoDBClient, table: str) -> list[str]:
    pages = dynamodb.get_paginator("scan").paginate(
        TableName=table,
        ConsistentRead=True,
        FilterExpression="#kind = :event",
        ExpressionAttributeNames={"#kind": "kind"},
        ExpressionAttributeValues={":event": {"S": "EVENT"}},
        ProjectionExpression="sk",
    )
    ids = []
    for page in pages:
        for item in page.get("Items", []):
            key = item["sk"]["S"]
            assert key.startswith("EVENT#")
            ids.append(key.removeprefix("EVENT#"))
    return sorted(ids)


def test_broker_sigkill_preserves_committed_mqtt_queue() -> None:
    project = os.environ["COMPOSE_PROJECT_NAME"]
    assert re.fullmatch(r"herbie-mqtt-restart-[a-z0-9-]+", project), "not a drill project"
    compose = ("compose", "--file", "compose.yaml", "--project-name", project)
    container = _docker(*compose, "ps", "--quiet", "rabbitmq")
    assert re.fullmatch(r"[0-9a-f]{64}", container), "expected exactly one RabbitMQ container"
    mount_format = (
        '{{range .Mounts}}{{if eq .Destination "/var/lib/rabbitmq"}}'
        "{{.Type}}:{{.Name}}{{end}}{{end}}"
    )
    volume = f"{project}_rabbitmq-data"
    assert _docker("inspect", "--format", mount_format, container) == f"volume:{volume}"
    for port in (1883, 5672, 15672):
        assert _docker(*compose, "port", "rabbitmq", str(port)) == f"127.0.0.1:{port}"
    assert _docker(*compose, "port", "dynamodb", "8000") == "127.0.0.1:8001"

    wait_until(lambda: bool(rabbit_api("GET", "/overview")), description="RabbitMQ management API")
    seed = uuid4().hex
    table = f"herbie-telemetry-restart-{seed}"
    publications = list(
        generate_scenario(
            Scenario(
                tenants=1,
                chargers_per_tenant=1,
                rounds=3,
                seed=seed,
                starts_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
    )
    first = publications[0].event
    identity = DeviceIdentity(first.tenant_id, first.charger_id)
    username, client_id = provision_device(identity)
    environment = worker_environment(table, "unused", identity, "telemetry")
    environment.update(HERBIE_DATABASE_URL="", HERBIE_AMQP_PREFETCH="1")
    with closing(
        boto3.client(
            "dynamodb",
            endpoint_url=DYNAMODB_ENDPOINT,
            region_name="us-east-1",
            aws_access_key_id=AWS_ACCESS_KEY,
            aws_secret_access_key=AWS_SECRET_KEY,
            config=Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1}),
        )
    ) as dynamodb:
        wait_until(lambda: bool(dynamodb.list_tables()), timeout=60, description="DynamoDB Local")
        # Bootstrap the ordinary topology and register the device, then leave no consumer running.
        worker = start_worker(environment)
        try:
            _wait_for_queue(0, consumers=1)
            assert_process_running(worker, "bootstrap telemetry worker")
        finally:
            stop_process(worker)
        _wait_for_queue(0, consumers=0)

        published_ids = []
        for publication in publications:
            payload = publication.event.model_dump_json(exclude_none=True).encode()
            assert mqtt_publish(username, client_id, publication.topic, payload)
            published_ids.append(str(publication.event.message_id))
        assert len(set(published_ids)) == len(publications)
        assert _stored_event_ids(dynamodb, table) == []
        before = _wait_for_queue(len(published_ids), consumers=0)

        started = time.monotonic()
        _docker("kill", "--signal", "SIGKILL", container)
        exit_state = _docker(
            "inspect", "--format", "{{.State.Status}}:{{.State.ExitCode}}", container
        )
        assert exit_state == "exited:137"
        _docker(*compose, "start", "rabbitmq")
        after_restart = _wait_for_queue(len(published_ids), consumers=0)
        broker_recovery = time.monotonic() - started
        assert _docker(*compose, "ps", "--quiet", "rabbitmq") == container
        assert _docker("inspect", "--format", mount_format, container) == f"volume:{volume}"

        expected_ids = sorted(published_ids)
        worker = start_worker(environment)
        try:
            wait_until(
                lambda: (
                    assert_process_running(worker, "recovery telemetry worker")
                    and _stored_event_ids(dynamodb, table) == expected_ids
                ),
                timeout=60,
                description="acknowledged telemetry IDs in DynamoDB Local",
            )
            after_drain = _wait_for_queue(0, consumers=1)
            assert_process_running(worker, "recovery telemetry worker")
            durable_ids = _stored_event_ids(dynamodb, table)
            assert durable_ids == expected_ids
            drill_recovery = time.monotonic() - started
        finally:
            stop_process(worker)

    evidence = {
        "queue": TELEMETRY_QUEUE,
        "queue_type": "durable classic",
        "container_after_sigkill": exit_state,
        "rabbitmq_data_volume": volume,
        "queue_before_kill": before,
        "queue_after_restart": after_restart,
        "queue_after_drain": after_drain,
        "qos_1_puback_message_ids": published_ids,
        "durable_event_message_ids": durable_ids,
        "broker_recovery_seconds": round(broker_recovery, 3),
        "drill_recovery_seconds": round(drill_recovery, 3),
    }
    print(json.dumps(evidence, sort_keys=True))
    if path := os.environ.get("HERBIE_MQTT_EVIDENCE_PATH"):
        Path(path).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
