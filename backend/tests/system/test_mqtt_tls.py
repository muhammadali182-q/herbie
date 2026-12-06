"""Hosted MQTT mutual-TLS authentication and ACL roundtrip."""

import json
import os
import socket
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from queue import Queue
from typing import Any, cast
from uuid import uuid4

import paho.mqtt.client as mqtt
import pytest
from paho.mqtt.enums import CallbackAPIVersion
from paho.mqtt.properties import Properties
from paho.mqtt.reasoncodes import ReasonCode
from test_mqtt_ingestion import DEVICE_PASSWORD, provision_device, rabbit_api, wait_until

from herbie.telemetry.topic import DeviceIdentity
from herbie_simulator.scenario import Scenario, generate_scenario

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(
        os.environ.get("HERBIE_RUN_MQTT_TLS_SYSTEM_TESTS") != "1",
        reason="set HERBIE_RUN_MQTT_TLS_SYSTEM_TESTS=1 with the disposable TLS broker",
    ),
]

HOST = "127.0.0.1"
TIMEOUT = 10


@dataclass
class _Replies:
    connected: Queue[int] = field(default_factory=Queue)
    subscribed: Queue[list[int]] = field(default_factory=Queue)
    published: Queue[int | None] = field(default_factory=Queue)
    received: Queue[mqtt.MQTTMessage] = field(default_factory=Queue)


@contextmanager
def _device_session(
    port: int,
    context: ssl.SSLContext,
    username: str,
    client_id: str,
    *,
    password: str = DEVICE_PASSWORD,
) -> Iterator[tuple[mqtt.Client, _Replies]]:
    replies = _Replies()
    client = mqtt.Client(
        CallbackAPIVersion.VERSION2,
        client_id=client_id,
        protocol=mqtt.MQTTv5,
        reconnect_on_failure=False,
    )
    client.username_pw_set(username, password)
    client.tls_set_context(context)

    def on_connect(
        _client: mqtt.Client,
        _userdata: object,
        _flags: mqtt.ConnectFlags,
        reason: ReasonCode,
        _properties: Properties | None,
    ) -> None:
        replies.connected.put(reason.value)

    def on_subscribe(
        _client: mqtt.Client,
        _userdata: object,
        _mid: int,
        reasons: list[ReasonCode],
        _properties: Properties | None,
    ) -> None:
        replies.subscribed.put([reason.value for reason in reasons])

    def on_publish(
        _client: mqtt.Client,
        _userdata: object,
        _mid: int,
        reason: ReasonCode,
        _properties: Properties | None,
    ) -> None:
        replies.published.put(reason.value)

    def on_disconnect(
        _client: mqtt.Client,
        _userdata: object,
        _flags: mqtt.DisconnectFlags,
        _reason: ReasonCode,
        _properties: Properties | None,
    ) -> None:
        replies.published.put(None)

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_publish = on_publish
    client.on_disconnect = on_disconnect
    client.on_message = lambda _client, _userdata, message: replies.received.put(message)
    try:
        assert client.connect(HOST, port, keepalive=30) == mqtt.MQTT_ERR_SUCCESS
        assert client.loop_start() == mqtt.MQTT_ERR_SUCCESS
        yield client, replies
    finally:
        client.disconnect()
        client.loop_stop()


def test_mqtt_mutual_tls_roundtrip_and_device_acl() -> None:
    port = int(os.environ["HERBIE_MQTT_TLS_PORT"])
    pki = Path(os.environ["HERBIE_MQTT_TLS_DIR"])
    ca_file = str(pki / "broker" / "ca.pem")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=ca_file)
    context.load_cert_chain(pki / "client.pem", pki / "client.key")

    wait_until(
        lambda: any(
            listener["protocol"] == "mqtt/ssl" and listener["port"] == 8883
            for listener in rabbit_api("GET", "/overview")["listeners"]
        ),
        timeout=60,
        description="RabbitMQ MQTT TLS listener",
    )
    nonce = uuid4().hex
    scenario = Scenario(tenants=2, chargers_per_tenant=1, rounds=1, seed=nonce)
    own, foreign = generate_scenario(scenario)
    identity = DeviceIdentity(own.event.tenant_id, own.event.charger_id)
    username, client_id = provision_device(identity)
    own_prefix = own.topic.removesuffix("/up/telemetry")
    own_command = f"{own_prefix}/down/commands"
    foreign_command = f"{foreign.topic.removesuffix('/up/telemetry')}/down/commands"
    payload = own.event.model_dump_json(exclude_none=True)
    probe = f"herbie-tls-probe-{nonce}"
    queue = f"/queues/%2F/{probe}"
    rabbit_api("PUT", queue, {"durable": False, "auto_delete": False, "arguments": {}})
    rabbit_api(
        "POST",
        f"/bindings/%2F/e/amq.topic/q/{probe}",
        {"routing_key": "herbie.v1.tenants.*.chargers.*.up.#", "arguments": {}},
    )

    session = (port, context, username, client_id)
    with _device_session(*session, password="incorrect") as (_, replies):
        assert replies.connected.get(timeout=TIMEOUT) == 134  # Bad User Name or Password

    for topic in (foreign.topic, f"{own.topic}/extra"):
        with _device_session(*session) as (device, replies):
            assert replies.connected.get(timeout=TIMEOUT) == 0
            assert device.publish(topic, payload, qos=1).rc == mqtt.MQTT_ERR_SUCCESS
            # RabbitMQ 4.1 closes unauthorized publishers without a PUBACK.
            assert replies.published.get(timeout=TIMEOUT) is None, topic

    for topic in (foreign_command, f"{own_prefix}/down/#"):
        with _device_session(*session) as (device, replies):
            assert replies.connected.get(timeout=TIMEOUT) == 0
            assert device.subscribe(topic, qos=1)[0] == mqtt.MQTT_ERR_SUCCESS
            assert replies.subscribed.get(timeout=TIMEOUT) == [135], topic  # Not Authorized

    with _device_session(*session) as (device, replies):
        assert replies.connected.get(timeout=TIMEOUT) == 0
        tls_socket = device.socket()
        assert isinstance(tls_socket, ssl.SSLSocket)
        tls_version = tls_socket.version()
        assert tls_version in ("TLSv1.2", "TLSv1.3")
        assert device.subscribe(own_command, qos=1)[0] == mqtt.MQTT_ERR_SUCCESS
        assert replies.subscribed.get(timeout=TIMEOUT) == [1]
        assert device.publish(own.topic, payload, qos=1).rc == mqtt.MQTT_ERR_SUCCESS
        assert replies.published.get(timeout=TIMEOUT) == 0

        messages = cast(
            list[dict[str, Any]],
            rabbit_api(
                "POST",
                f"{queue}/get",
                {"count": 10, "ackmode": "ack_requeue_false", "encoding": "auto", "truncate": 4096},
            ),
        )
        assert [(msg["routing_key"], msg["payload"]) for msg in messages] == [
            (own.topic.replace("/", "."), payload)
        ]
        echo = rabbit_api(
            "POST",
            "/exchanges/%2F/amq.topic/publish",
            {
                "routing_key": own_command.replace("/", "."),
                "properties": {"delivery_mode": 2},
                "payload": messages[0]["payload"],
                "payload_encoding": "string",
            },
        )
        assert echo["routed"] is True
        returned = replies.received.get(timeout=TIMEOUT)
        assert (returned.topic, returned.payload) == (own_command, payload.encode())
        assert returned.qos == 1 and not returned.retain

    without_cert = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    without_cert.load_verify_locations(cafile=ca_file)
    with (
        socket.create_connection((HOST, port), timeout=TIMEOUT) as tcp,
        pytest.raises(ssl.SSLError) as refused,
        without_cert.wrap_socket(tcp, server_hostname=HOST) as tls,
    ):
        # TLS 1.3 can report the peer's rejection on the first read.
        tls.read(1)
    alert = refused.value.reason
    assert alert in ("TLSV13_ALERT_CERTIFICATE_REQUIRED", "SSLV3_ALERT_HANDSHAKE_FAILURE")

    evidence = {
        "mqtt_tls_version": tls_version,
        "qos_1_roundtrip_message_id": str(own.event.message_id),
        "wrong_password_rejected": True,
        "off_topic_publishes_rejected": 2,
        "off_topic_subscriptions_rejected": 2,
        "missing_client_cert_alert": alert,
    }
    print(json.dumps(evidence, sort_keys=True))
    if path := os.environ.get("HERBIE_MQTT_EVIDENCE_PATH"):
        Path(path).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
