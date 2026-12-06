"""Hosted MQTT control, tenant ACL, and committed-delivery redelivery scenario."""

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from queue import Queue

import paho.mqtt.client as mqtt
import psycopg
import pytest
from paho.mqtt.enums import CallbackAPIVersion
from paho.mqtt.properties import Properties
from paho.mqtt.reasoncodes import ReasonCode
from test_mqtt_ingestion import (
    AMQP_URL,
    DEVICE_PASSWORD,
    ROOT,
    assert_process_running,
    mqtt_publish,
    mqtt_subscribe_allowed,
    queue_state,
    rabbit_api,
    start_worker,
    stop_process,
    wait_until,
)
from test_tenant_isolation import Database, Tenant, _bearer, _client
from test_tenant_isolation import database as database
from test_tenant_isolation import fleet as fleet
from test_tenant_isolation import tenant_settings as tenant_settings

from auth_tokens import SignedTokens
from herbie.config import Settings
from herbie.domain.sessions import CommandAck, PowerCommand
from herbie.telemetry.rabbitmq import CONTROL_QUEUE

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(
        os.environ.get("HERBIE_RUN_CONTROL_SYSTEM_TESTS") != "1",
        reason="set HERBIE_RUN_CONTROL_SYSTEM_TESTS=1 with disposable Compose services",
    ),
]


@contextmanager
def _subscribed_device(
    username: str, client_id: str, topic: str
) -> Iterator[tuple[mqtt.Client, Queue[mqtt.MQTTMessage], Queue[ReasonCode]]]:
    connected: Queue[ReasonCode] = Queue()
    subscribed: Queue[list[ReasonCode]] = Queue()
    received: Queue[mqtt.MQTTMessage] = Queue()
    published: Queue[ReasonCode] = Queue()
    device = mqtt.Client(
        CallbackAPIVersion.VERSION2,
        client_id=client_id,
        protocol=mqtt.MQTTv5,
        reconnect_on_failure=False,
    )
    device.username_pw_set(username, DEVICE_PASSWORD)

    def on_connect(
        _client: mqtt.Client,
        _userdata: object,
        _flags: mqtt.ConnectFlags,
        reason: ReasonCode,
        _properties: Properties | None,
    ) -> None:
        connected.put(reason)

    def on_subscribe(
        _client: mqtt.Client,
        _userdata: object,
        _mid: int,
        reasons: list[ReasonCode],
        _properties: Properties | None,
    ) -> None:
        subscribed.put(reasons)

    def on_publish(
        _client: mqtt.Client,
        _userdata: object,
        _mid: int,
        reason: ReasonCode,
        _properties: Properties,
    ) -> None:
        published.put(reason)

    device.on_connect = on_connect
    device.on_subscribe = on_subscribe
    device.on_publish = on_publish
    device.on_message = lambda _client, _userdata, message: received.put(message)
    assert device.connect("127.0.0.1", 1883, 30) == mqtt.MQTT_ERR_SUCCESS
    try:
        assert device.loop_start() == mqtt.MQTT_ERR_SUCCESS
        assert connected.get(timeout=10).value == 0
        assert device.subscribe(topic, qos=1)[0] == mqtt.MQTT_ERR_SUCCESS
        assert [reason.value for reason in subscribed.get(timeout=10)] == [1]
        yield device, received, published
    finally:
        device.disconnect()
        device.loop_stop()


def test_confirmed_command_and_ack_survive_post_commit_crash(
    database: Database, fleet: list[Tenant], tenant_settings: Settings, signed_tokens: SignedTokens
) -> None:
    own, foreign, _ = fleet
    own_prefix = f"herbie/v1/tenants/{own.id}/chargers/{own.charger.id}"
    foreign_prefix = f"herbie/v1/tenants/{foreign.id}/chargers/{foreign.charger.id}"
    ack_topic = f"{own_prefix}/up/control/ack"
    command_topic = f"{own_prefix}/down/commands"
    username = f"control-{own.charger.id}"
    client_id = f"herbie-{username}"
    subscription_queue = re.escape(f"mqtt-subscription-{client_id}qos1")
    amq_resources = rf"\A(?:amq\.topic|{subscription_queue})\z"

    environment = os.environ.copy()
    for secret in (
        "POSTGRES_PASSWORD",
        "HERBIE_BOOTSTRAP_DATABASE_URL",
        "HERBIE_MIGRATION_DATABASE_URL",
    ):
        environment.pop(secret, None)
    environment.update(
        HERBIE_ENVIRONMENT="control-system-test",
        HERBIE_WORKER_ROLE="control",
        HERBIE_DATABASE_URL=database.serving,
        HERBIE_AMQP_URL=AMQP_URL,
        HERBIE_REGISTERED_DEVICES=json.dumps([f"{own.id}/{own.charger.id}"]),
    )

    wait_until(lambda: bool(rabbit_api("GET", "/overview")), description="RabbitMQ management API")
    with ExitStack() as cleanup:
        rabbit_api("PUT", f"/users/{username}", {"password": DEVICE_PASSWORD, "tags": ""})
        cleanup.callback(rabbit_api, "DELETE", f"/users/{username}")
        rabbit_api(
            "PUT",
            f"/permissions/%2F/{username}",
            {
                "configure": rf"\A{subscription_queue}\z",
                "write": amq_resources,
                "read": amq_resources,
            },
        )
        rabbit_api(
            "PUT",
            f"/topic-permissions/%2F/{username}",
            {
                "exchange": "amq.topic",
                "write": rf"\A{re.escape(ack_topic.replace('/', '.'))}\z",
                "read": rf"\A{re.escape(command_topic.replace('/', '.'))}\z",
            },
        )

        crash_script = Path(__file__).with_name("crash_before_control_ack_worker.py")
        crashing = subprocess.Popen(
            [sys.executable, str(crash_script)], cwd=ROOT, env=environment, text=True
        )
        cleanup.callback(stop_process, crashing)
        wait_until(
            lambda: (
                assert_process_running(crashing, "control crash worker")
                and queue_state(CONTROL_QUEUE)["consumers"] == 1
            ),
            description="control consumer",
        )
        assert not mqtt_subscribe_allowed(username, client_id, f"{foreign_prefix}/down/commands")
        assert not mqtt_publish(username, client_id, f"{foreign_prefix}/up/control/ack", b"{}")
        assert not mqtt_publish(username, client_id, f"{ack_topic}/extra", b"{}")

        with (
            _subscribed_device(username, client_id, command_topic) as (device, received, published),
            _client(tenant_settings) as api,
            psycopg.connect(database.bootstrap, autocommit=True) as observer,
        ):
            session_path = own.path("sessions")
            auth = _bearer(signed_tokens, own.admin)
            payload = {"charger_id": str(own.charger.id), "connector_id": 1, "weight": 1}
            with ThreadPoolExecutor(max_workers=2) as pool:
                retries = [
                    pool.submit(
                        api.post,
                        session_path,
                        headers=auth | {"Idempotency-Key": "control-session"},
                        json=payload,
                    )
                    for _ in range(2)
                ]
                first, replay = (request.result(timeout=15) for request in retries)
            assert first.status_code == replay.status_code == 201, (first.text, replay.text)
            assert first.json() == replay.json()
            conflict = api.post(
                session_path,
                headers=auth | {"Idempotency-Key": "another-session"},
                json=payload,
            )
            assert conflict.status_code == 409, conflict.text
            message = received.get(timeout=15)
            assert message.topic == command_topic and message.qos == 1 and not message.retain
            command = PowerCommand.model_validate_json(message.payload)
            assert command.tenant_id == own.id and command.charger_id == own.charger.id
            assert command.connector_id == 1
            assert command.target_w == own.charger.connectors[0].power_limit_w
            assert command.issued_at <= datetime.now(UTC) < command.expires_at

            def state() -> tuple[object, ...]:
                row = observer.execute(
                    """
                    SELECT p.published_at, p.acknowledged_at,
                           a.version, a.applied_version, a.applied_w
                    FROM control.power_commands AS p
                    JOIN control.allocations AS a USING (tenant_id, charger_id, connector_id)
                    WHERE p.tenant_id = %s AND p.id = %s
                    """,
                    (own.id, command.id),
                ).fetchone()
                assert row is not None
                return row

            wait_until(lambda: state()[0] is not None, description="confirmed outbox publication")
            assert state()[1:] == (None, command.version, 0, 0)
            ack = CommandAck(
                command_id=command.id,
                connector_id=command.connector_id,
                version=command.version,
                applied_w=command.target_w,
            )

            def send_ack(payload: CommandAck) -> None:
                result = device.publish(ack_topic, payload.model_dump_json(), qos=1)
                assert result.rc == mqtt.MQTT_ERR_SUCCESS
                assert published.get(timeout=10).value == 0

            before = queue_state(CONTROL_QUEUE).get("message_stats", {}).get("deliver_get", 0)
            send_ack(ack.model_copy(update={"version": ack.version + 1}))

            def mismatch_discarded() -> bool:
                assert_process_running(crashing, "control crash worker")
                queue = queue_state(CONTROL_QUEUE)
                return bool(
                    queue["messages"] == 0
                    and queue.get("message_stats", {}).get("deliver_get", 0) > before
                )

            wait_until(mismatch_discarded, description="rejection of mismatched command version")
            assert state()[1:] == (None, command.version, 0, 0)
            send_ack(ack)

            assert crashing.wait(timeout=30) == 23
            committed = state()
            assert committed[1] is not None
            assert committed[2:] == (command.version, command.version, command.target_w)
            wait_until(
                lambda: queue_state(CONTROL_QUEUE)["messages_ready"] == 1,
                description="committed ACK requeued after crash",
            )
            baseline = queue_state(CONTROL_QUEUE).get("message_stats", {})
            restarted = start_worker(environment)
            cleanup.callback(stop_process, restarted)

            def broker_acked_redelivery() -> bool:
                assert_process_running(restarted, "restarted control worker")
                queue = queue_state(CONTROL_QUEUE)
                stats = queue.get("message_stats", {})
                return bool(
                    queue["messages"] == 0
                    and stats.get("redeliver", 0) == baseline.get("redeliver", 0) + 1
                    and stats.get("ack", 0) == baseline.get("ack", 0) + 1
                )

            wait_until(broker_acked_redelivery, description="broker ACK of idempotent redelivery")
            assert state() == committed
