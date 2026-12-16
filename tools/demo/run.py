"""Run the disposable H.E.R.B.I.E. Phase 7 Compose demo and record observations."""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import boto3
import jwt
import paho.mqtt.client as mqtt
import psycopg
from botocore.config import Config
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.exceptions import ConnectionError as AWSConnectionError
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from herbie.domain.billing import Invoice, SessionCharge
from herbie.domain.sessions import CommandAck, PowerCommand, Session
from herbie.telemetry.contracts import ChargerStatus, TelemetryPayload
from herbie.telemetry.rabbitmq import CONTROL_QUEUE, TELEMETRY_QUEUE
from herbie.tenancy.migrate import MIGRATION_ROLE, SERVING_ROLE
from herbie_simulator.scenario import Scenario, SimulatedPublication, generate_scenario

ROOT = Path(__file__).resolve().parents[2]
LOOPBACK = "127.0.0.1"
PORTS = (1883, 5173, 5432, 5672, 8001, 8080, 9000, 9001, 15672, 15692)
INFRA = ("postgres", "rabbitmq", "dynamodb", "minio")
APP = ("api", "web", "worker", "control-worker", "archive-worker")
TABLE, BUCKET, REGION = "herbie-demo-telemetry", "herbie-demo-raw", "us-east-1"
ISSUER, AUDIENCE, SUBJECT = "https://herbie-demo.invalid/issuer", "herbie-demo-api", "demo-admin"
POWER_W, BASELINE_WH, DELTA_WH = 7_200, 1_000, 500


class DemoError(RuntimeError):
    """A diagnostic that is safe to include in evidence."""


class HTTPStatusError(DemoError):
    def __init__(self, method: str, port: int, path: str, status: int) -> None:
        self.status = status
        super().__init__(f"{method} loopback:{port}{path} returned HTTP {status}")


def require(condition: bool, diagnostic: str) -> None:
    if not condition:
        raise DemoError(diagnostic)


def diagnostic(error: BaseException) -> str:
    if isinstance(error, DemoError):
        return str(error)
    if isinstance(error, ClientError):
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return f"storage HTTP {status}" if isinstance(status, int) else "storage request failed"
    return type(error).__name__


def process(args: list[str], env: dict[str, str], operation: str, timeout: int) -> str:
    # Compose is a CLI plugin; end its process tree before attempting teardown on timeout.
    with subprocess.Popen(
        args,
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        start_new_session=os.name != "nt",
    ) as child:
        try:
            output, errors = child.communicate(timeout=timeout)
        except BaseException as error:
            if os.name == "nt":
                with suppress(OSError, subprocess.TimeoutExpired):
                    subprocess.run(
                        ["taskkill", "/T", "/F", "/PID", str(child.pid)],
                        env=env,
                        timeout=5,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                with suppress(OSError):
                    child.kill()
            else:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
            if isinstance(error, subprocess.TimeoutExpired):
                raise DemoError(f"{operation} timed out after {timeout}s") from None
            raise
    if child.returncode:
        reason = f"exit {child.returncode}"
        for marker, hint in (
            ("address already in use", "loopback port collision"),
            ("port is already allocated", "loopback port collision"),
            ("cannot connect to the docker daemon", "local Docker daemon unavailable"),
            ("no matching manifest", "no image for the runner architecture"),
            ("unhealthy", "container health check failed"),
            ("failed to solve", "image build failed"),
        ):
            if marker in (output + errors).lower():
                reason += f": {hint}"
                break
        raise DemoError(f"{operation} failed ({reason})")
    return output


class Stack:
    def __init__(self, directory: Path) -> None:
        self.name = f"herbie-demo-{uuid4().hex}"
        self.owned = False
        self.docker = ["docker", "--context", "default"]
        blocked = (
            "COMPOSE_",
            "DOCKER_",
            "BUILDX_",
            "BUILDKIT_",
            "HERBIE_",
            "AWS_",
            "PG",
            "POSTGRES_",
            "RABBITMQ_",
            "MINIO_",
        )
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(blocked)}
        self.env["BUILDX_BUILDER"] = "default"
        empty = directory / "empty.env"
        empty.touch()
        override = directory / "demo.yaml"
        # Disable raw logs, CLI-injected proxies, and the base archive worker's service env file.
        override.write_text(
            "x-demo-runtime: &demo-runtime\n"
            "  logging: {driver: none}\n"
            "  environment:\n"
            "    AWS_EC2_METADATA_DISABLED: 'true'\n"
            "    NO_PROXY: '*'\n"
            "    no_proxy: '*'\n"
            + "".join(
                f"    {key}: ''\n"
                for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY")
                for key in (proxy, proxy.lower())
            )
            + "services:\n"
            + "".join(f"  {name}:\n    <<: *demo-runtime\n" for name in INFRA + APP)
            + "    env_file: !reset []\n",
            encoding="utf-8",
        )
        self.options = [
            "compose",
            "--ansi",
            "never",
            "--project-name",
            self.name,
            "--project-directory",
            str(ROOT),
            "--env-file",
            str(empty),
            "-f",
            str(ROOT / "compose.yaml"),
            "-f",
            str(override),
            "--profile",
            "app",
            "--profile",
            "control",
        ]

    def compose(self, operation: str, *args: str, timeout: int = 20) -> str:
        return process(self.docker + self.options + list(args), self.env, operation, timeout)

    def resources(self, filter_value: str) -> list[str]:
        return [
            kind
            for kind, flags in (("container", ["--all"]), ("network", []), ("volume", []))
            if process(
                [*self.docker, kind, "ls", *flags, "--filter", filter_value, "--quiet"],
                self.env,
                f"list local Docker {kind} resources",
                15,
            ).strip()
        ]

    @property
    def project_label(self) -> str:
        return f"label=com.docker.compose.project={self.name}"

    def preflight(self) -> None:
        require(
            not self.resources(f"name={self.name}") and not self.resources(self.project_label),
            "the generated Docker project name is already in use; nothing was removed",
        )
        published = process(
            [*self.docker, "container", "ls", "--format", "{{.Ports}}"],
            self.env,
            "list published Docker ports",
            15,
        )
        occupied = set()
        for start, end in re.findall(r":(\d+)(?:-(\d+))?->\d+(?:-\d+)?/tcp\b", published):
            occupied.update(port for port in PORTS if int(start) <= port <= int(end or start))
        for port in set(PORTS) - occupied:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind((LOOPBACK, port))
                    probe.listen(1)
                except OSError:
                    occupied.add(port)
        if occupied:
            ports = ", ".join(map(str, sorted(occupied)))
            raise DemoError(
                f"loopback ports unavailable: {ports}; existing services were left alone"
            )

    def states(self) -> dict[str, str]:
        rows = self.compose(
            "read service status",
            "ps",
            "--all",
            "--format",
            "{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}",
        )
        states = {}
        for line in rows.splitlines():
            if match := re.fullmatch(r"([a-z-]+)\|([a-z]+)\|([a-z]*)\|(-?\d+)", line):
                service, state, health, exit_code = match.groups()
                if service in INFRA + APP:
                    states[service] = f"{state}/{health or 'no-healthcheck'} (exit {exit_code})"
        return states

    def down(self) -> None:
        self.compose(
            "remove demo stack",
            "down",
            "--volumes",
            "--rmi",
            "local",
            "--timeout",
            "10",
            timeout=90,
        )
        leftover = self.resources(self.project_label)
        require(not leftover, f"demo resources remain after down: {', '.join(leftover)}")


def http(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    statuses: tuple[int, ...] = (200,),
) -> tuple[str, bytes]:
    request_headers = dict(headers or {})
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    with closing(HTTPConnection(LOOPBACK, port, timeout=5)) as connection:
        connection.request(
            method,
            path,
            None if body is None else json.dumps(body),
            headers=request_headers,
        )
        with connection.getresponse() as response:
            if response.status not in statuses:
                raise HTTPStatusError(method, port, path, response.status)
            limit = 2 * 1024 * 1024
            payload = response.read(limit + 1)
            require(len(payload) <= limit, "loopback HTTP response exceeded the demo size limit")
            return response.getheader("Content-Type", ""), payload


def wait_for[T](description: str, read: Callable[[], T | None], timeout: int = 45) -> T:
    end = time.monotonic() + timeout
    last = "expected state not observed"
    while time.monotonic() < end:
        try:
            if (value := read()) is not None:
                return value
        except HTTPStatusError as error:
            if error.status not in (404, 502, 503):
                raise
            last = diagnostic(error)
        except ClientError as error:
            if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") not in (
                500,
                502,
                503,
                504,
            ):
                raise
            last = diagnostic(error)
        except (
            OSError,
            HTTPException,
            AWSConnectionError,
            ReadTimeoutError,
            psycopg.OperationalError,
        ) as error:
            last = diagnostic(error)
        time.sleep(0.25)
    raise DemoError(f"timed out waiting for {description} ({last})")


def mqtt_result[T](queue: Queue[T], operation: str, timeout: float = 10) -> T:
    try:
        return queue.get(timeout=timeout)
    except Empty:
        raise DemoError(f"timed out waiting for MQTT {operation}") from None


@contextmanager
def mqtt_device(
    username: str,
    password: str,
    client_id: str,
    command_topic: str,
) -> Iterator[tuple[Callable[[str, str], int], Queue[mqtt.MQTTMessage]]]:
    connected: Queue[int] = Queue()
    subscribed: Queue[list[int]] = Queue()
    published: Queue[tuple[int, int]] = Queue()
    received: Queue[mqtt.MQTTMessage] = Queue()
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=client_id,
        protocol=mqtt.MQTTv5,
        reconnect_on_failure=False,
    )
    client.connect_timeout = 5
    client.username_pw_set(username, password)
    client.on_connect = lambda _c, _u, _f, reason, _p: connected.put(reason.value)
    client.on_subscribe = lambda _c, _u, _m, reasons, _p: subscribed.put([r.value for r in reasons])
    client.on_publish = lambda _c, _u, mid, reason, _p: published.put((mid, reason.value))
    client.on_message = lambda _c, _u, message: received.put(message)

    def publish(topic: str, payload: str) -> int:
        result = client.publish(topic, payload, qos=1, retain=False)
        require(result.rc == mqtt.MQTT_ERR_SUCCESS, f"MQTT publish failed (code {result.rc})")
        mid, reason = mqtt_result(published, "PUBACK")
        require(mid == result.mid and reason == 0, f"MQTT publish not confirmed (reason {reason})")
        return reason

    try:
        require(
            client.connect(LOOPBACK, 1883, keepalive=30) == mqtt.MQTT_ERR_SUCCESS,
            "MQTT socket connect failed",
        )
        require(client.loop_start() == mqtt.MQTT_ERR_SUCCESS, "MQTT network loop failed to start")
        reason = mqtt_result(connected, "CONNACK")
        require(reason == 0, f"MQTT broker refused device connection (reason {reason})")
        require(
            client.subscribe(command_topic, qos=1)[0] == mqtt.MQTT_ERR_SUCCESS,
            "MQTT command subscription could not be sent",
        )
        reasons = mqtt_result(subscribed, "SUBACK")
        require(reasons == [1], f"MQTT command subscription did not grant QoS 1 ({reasons})")
        yield publish, received
    finally:
        client.disconnect()
        client.loop_stop()


def verify_telemetry(
    publication: SimulatedPublication,
    dynamodb: Any,
    s3: Any,
    observed: dict[str, Any],
) -> None:
    event = publication.event
    partition = (
        f"TENANT#{event.tenant_id}#CHARGER#{event.charger_id}#CONNECTOR#{event.connector_id:04d}"
    )

    def read_event() -> dict[str, Any] | None:
        return dynamodb.get_item(
            TableName=TABLE,
            ConsistentRead=True,
            Key={"pk": {"S": partition}, "sk": {"S": f"EVENT#{event.message_id}"}},
        ).get("Item")

    item = wait_for("the immutable DynamoDB event", read_event)
    fingerprint = event.semantic_fingerprint()
    require(
        item["kind"]["S"] == "EVENT"
        and item["event_json"]["S"] == event.canonical_json()
        and item["fingerprint"]["S"] == fingerprint
        and item["topic"]["S"] == publication.topic,
        "DynamoDB event differs from the simulator publication",
    )
    received_at = (
        datetime.fromisoformat(item["received_at"]["S"]).isoformat().replace("+00:00", "Z")
    )
    observed["dynamodb"] = {
        "table": TABLE,
        "message_id": str(event.message_id),
        "fingerprint": fingerprint,
        "received_at": received_at,
    }

    # This is the only event published so far, so the canonical batch must contain exactly one line.
    record = {
        "archive_schema_version": "1.0",
        "event": json.loads(event.canonical_json()),
        "fingerprint": fingerprint,
        "received_at": received_at,
        "topic": publication.topic,
    }
    canonical = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
    checksum = hashlib.sha256(canonical).hexdigest()
    hour = event.occurred_at
    key = (
        f"raw/tenant_id={event.tenant_id}/year={hour:%Y}/month={hour:%m}/"
        f"day={hour:%d}/hour={hour:%H}/{checksum[:24]}.jsonl.gz"
    )

    def receipt() -> dict[str, Any] | None:
        current = read_event()
        return current if current and "archive_object_key" in current else None

    archived = wait_for("the DynamoDB archive receipt", receipt)
    require(
        archived["archive_object_key"]["S"] == key
        and archived["archive_checksum"]["S"] == checksum,
        "archive receipt does not match the canonical event",
    )
    obj = s3.get_object(Bucket=BUCKET, Key=key)
    with closing(obj["Body"]) as stream, gzip.GzipFile(fileobj=stream) as compressed:
        require(
            compressed.read(len(canonical) + 1) == canonical, "MinIO gzip NDJSON is not canonical"
        )
    require(
        obj["ContentEncoding"] == "gzip"
        and obj["ContentType"] == "application/x-ndjson"
        and obj["Metadata"]
        == {
            "canonical-sha256": checksum,
            "event-count": "1",
            "archive-schema-version": "1.0",
        },
        "MinIO archive metadata does not match the canonical record",
    )
    observed["minio"] = {"bucket": BUCKET, "key": key, "canonical_sha256": checksum, "records": 1}


def database_clock(connection: psycopg.Connection) -> datetime:
    row = connection.execute("SELECT clock_timestamp()").fetchone()
    if row is None:
        raise DemoError("PostgreSQL did not return its clock")
    return row[0].astimezone(UTC)


def phase(report: dict[str, Any], name: str) -> None:
    report["last_stage"] = name
    print(f"[{report['project']}] {name}", flush=True)


def exercise(
    report: dict[str, Any],
    publication: SimulatedPublication,
    signing_key: rsa.RSAPrivateKey,
    db: psycopg.Connection,
    dynamodb: Any,
    s3: Any,
    device_username: str,
    device_password: str,
    client_id: str,
    command_topic: str,
    ack_topic: str,
) -> None:
    observed = report["observed"]
    initial = publication.event
    tenant, charger, connector = initial.tenant_id, initial.charger_id, initial.connector_id
    prefix = f"/api/v1/tenants/{tenant}"
    site, tariff = str(uuid4()), str(uuid4())
    pricing = {"currency": "EUR", "energy_minor_per_kwh": 37, "session_fee_minor": 25}

    def api(
        method: str,
        route: str,
        body: dict[str, Any] | None = None,
        *,
        status: int = 200,
        key: str | None = None,
    ) -> dict[str, Any]:
        issued = int(database_clock(db).timestamp())
        token = jwt.encode(
            {"iss": ISSUER, "aud": AUDIENCE, "sub": SUBJECT, "iat": issued, "exp": issued + 120},
            signing_key,
            algorithm="RS256",
        )
        headers = {"Authorization": f"Bearer {token}"}
        if key:
            headers["Idempotency-Key"] = key
        return json.loads(
            http(
                5173,
                method,
                prefix + route,
                headers=headers,
                body=body,
                statuses=(status,),
            )[1]
        )

    phase(report, "register site, charger and tariff through the authorized dashboard proxy")
    for route, request, status in (
        ("/sites", {"id": site, "name": "Demo site", "power_limit_w": 12_000}, 200),
        (
            "/chargers",
            {
                "id": str(charger),
                "site_id": site,
                "name": "Demo charger",
                "power_limit_w": POWER_W,
                "connectors": [{"id": connector, "power_limit_w": POWER_W}],
            },
            200,
        ),
        ("/tariffs", {"id": tariff, "name": "Demo tariff", **pricing}, 201),
    ):
        saved = api("POST", route, request, status=status)
        require(
            all(saved[field] == value for field, value in request.items()),
            f"{route} write mismatch",
        )
        if route == "/tariffs":
            require(saved["version"] == 1, "the demo tariff was not created at version 1")
    observed["fleet"] = {
        "tenant_id": str(tenant),
        "site_id": site,
        "charger_id": str(charger),
        "connector_id": connector,
        "tariff_id": tariff,
        "tariff_version": 1,
    }

    phase(report, "publish simulator telemetry and verify DynamoDB and canonical MinIO archive")
    with mqtt_device(device_username, device_password, client_id, command_topic) as (
        publish,
        inbox,
    ):
        reason = publish(publication.topic, initial.model_dump_json(exclude_none=True))
        observed["mqtt"] = {
            "protocol": "5",
            "qos": 1,
            "puback_reason": reason,
            "source": "simulator event",
            "message_id": str(initial.message_id),
        }
        verify_telemetry(publication, dynamodb, s3, observed)

        phase(
            report, "verify dashboard HTML, JavaScript asset and protected live telemetry over HTTP"
        )
        content_type, html = http(5173, "GET", "/")
        asset = re.search(rb'<script\b[^>]*\bsrc="(/assets/[A-Za-z0-9_.-]+\.js)"', html)
        require(
            content_type.startswith("text/html")
            and b'<div id="root"></div>' in html
            and asset is not None,
            "dashboard HTML did not reference a built JavaScript bundle",
        )
        asset_path = asset[1].decode("ascii")
        js_type, bundle = http(5173, "GET", asset_path)
        require(
            "javascript" in js_type and bool(bundle), "dashboard JavaScript asset was not served"
        )
        latest_route = "/chargers/latest"
        http(5173, "GET", prefix + latest_route, statuses=(401,))
        expected_latest = {"items": [initial.model_dump(mode="json")], "next_cursor": None}
        wait_for(
            "authorized dashboard latest telemetry",
            lambda: True if api("GET", latest_route) == expected_latest else None,
        )
        observed["dashboard_http"] = {
            "html_status": 200,
            "javascript_status": 200,
            "unauthenticated_status": 401,
            "authorized_status": 200,
            "latest_message_id": str(initial.message_id),
            "browser_executed": False,
        }

        def apply_command(
            label: str, watts: int, previous: PowerCommand | None = None
        ) -> PowerCommand:
            deadline = time.monotonic() + 25
            while True:
                message = mqtt_result(inbox, label, max(0, deadline - time.monotonic()))
                require(
                    message.topic == command_topic and message.qos == 1 and not message.retain,
                    f"invalid MQTT envelope for {label}",
                )
                command = PowerCommand.model_validate_json(message.payload)
                if command != previous or time.monotonic() >= deadline:
                    break
            prior_w, prior_version = (previous.target_w, previous.version) if previous else (0, 0)
            require(
                (command.tenant_id, command.charger_id, command.connector_id)
                == (tenant, charger, connector)
                and (command.target_w, command.version) == (watts, prior_version + 1)
                and command.issued_at <= database_clock(db) < command.expires_at,
                f"invalid scope, version, target or expiry for {label}",
            )
            allocation = {
                "site_id": site,
                "charger_id": str(charger),
                "connector_id": connector,
                "target_w": watts,
                "version": command.version,
            }
            pending = allocation | {"applied_w": prior_w, "applied_version": prior_version}
            require(api("GET", "/allocations")["items"] == [pending], f"{label} was not pending")
            ack = CommandAck(
                command_id=command.id,
                connector_id=connector,
                version=command.version,
                applied_w=watts,
            )
            reason = publish(ack_topic, ack.model_dump_json())
            evidence = {"command": command.model_dump(mode="json"), "ack_puback_reason": reason}
            observed[label] = evidence
            applied = allocation | {"applied_w": watts, "applied_version": command.version}
            evidence["allocation"] = wait_for(
                f"{label} applied allocation",
                lambda: applied if api("GET", "/allocations")["items"] == [applied] else None,
            )
            return command

        phase(report, "start priced session and acknowledge versioned MQTT power command")
        session = Session.model_validate(
            api(
                "POST",
                "/sessions",
                {
                    "charger_id": str(charger),
                    "connector_id": connector,
                    "weight": 1,
                    "tariff_id": tariff,
                },
                status=201,
                key="phase7-demo-start",
            )
        )
        require(
            session.state == "active"
            and session.charger_id == charger
            and session.connector_id == connector
            and session.tariff_id == UUID(tariff)
            and session.tariff_version == 1
            and all(getattr(session, field) == value for field, value in pricing.items()),
            "active session did not snapshot the selected tariff and connector",
        )
        observed["session_started"] = session.model_dump(mode="json")
        active_command = apply_command("power_start", POWER_W)

        phase(report, "send cumulative baseline and delta while active and wait for metering")
        observed["meter"] = []
        for sequence, (wh, decision, delta) in enumerate(
            (
                (BASELINE_WH, "baseline", 0),
                (BASELINE_WH + DELTA_WH, "advanced", DELTA_WH),
            ),
            start=1,
        ):
            now = database_clock(db)
            event = initial.model_copy(
                update={
                    "message_id": uuid4(),
                    "sequence": sequence,
                    "occurred_at": now,
                    "sent_at": now,
                    "payload": TelemetryPayload(
                        power_w=POWER_W,
                        cumulative_energy_wh=wh,
                        status=ChargerStatus.CHARGING,
                    ),
                }
            )
            reason = publish(publication.topic, event.model_dump_json(exclude_none=True))
            row = wait_for(
                f"PostgreSQL meter decision for sequence {sequence}",
                lambda message_id=event.message_id: db.execute(
                    "SELECT decision, cumulative_energy_wh, delta_wh, energy_wh "
                    "FROM control.session_meter_decisions "
                    "WHERE tenant_id = %s AND session_id = %s AND message_id = %s",
                    (tenant, session.id, message_id),
                ).fetchone(),
            )
            require(
                row == (decision, wh, delta, delta), f"wrong meter decision for sequence {sequence}"
            )
            observed["meter"].append(
                {
                    "message_id": str(event.message_id),
                    "sequence": sequence,
                    "puback_reason": reason,
                    "decision": row[0],
                    "cumulative_wh": row[1],
                    "delta_wh": row[2],
                    "energy_wh": int(row[3]),
                }
            )

        phase(report, "stop session and acknowledge the newer zero-watt release command")
        stopped = Session.model_validate(
            api("POST", f"/sessions/{session.id}/stop", key="phase7-demo-stop")
        )
        stopped_at = stopped.stopped_at
        if stopped_at is None or stopped != session.model_copy(
            update={
                "state": "stopped",
                "stopped_at": stopped_at,
            }
        ):
            raise DemoError("session did not stop or its snapshot changed")
        observed["session_stopped"] = stopped.model_dump(mode="json")
        apply_command("power_release", 0, active_command)

    phase(report, "finalize session charge and closed-period invoice, then reissue the invoice")
    charge = SessionCharge.model_validate(api("POST", f"/billing/charges/{session.id}"))
    energy_minor = (DELTA_WH * pricing["energy_minor_per_kwh"] + 500) // 1_000
    require(
        (charge.session_id, charge.tariff_id, charge.tariff_version)
        == (session.id, UUID(tariff), 1)
        and (charge.energy_wh, charge.energy_minor, charge.total_minor)
        == (DELTA_WH, energy_minor, energy_minor + pricing["session_fee_minor"])
        and all(getattr(charge, field) == value for field, value in pricing.items()),
        "finalized charge does not match the metered delta and tariff snapshot",
    )
    observed["charge"] = charge.model_dump(mode="json")
    # Lifecycle counts use a half-open period. Release has already taken place after the stop.
    end = stopped_at + timedelta(microseconds=1)
    period = {"period_start": session.started_at.isoformat(), "period_end": end.isoformat()}
    invoice_body = api("POST", "/billing/invoices", period)
    invoice = Invoice.model_validate(invoice_body)
    require(
        (invoice.period_start, invoice.period_end) == (session.started_at, end)
        and invoice.created_at >= end
        and (invoice.starts, invoice.completed_sessions) == (1, 1)
        and (invoice.currency, invoice.rate_minor_per_completed_session, invoice.total_minor)
        == ("USD", 5, 5),
        "closed-period invoice does not reconcile one start and one completed session",
    )
    observed["invoice"] = invoice.model_dump(mode="json")
    require(
        api("POST", "/billing/invoices", period) == invoice_body,
        "invoice reissue changed the invoice",
    )
    require(
        api("GET", "/billing/invoices") == {"items": [invoice_body], "next_cursor": None},
        "dashboard invoice listing does not contain exactly the original invoice",
    )
    observed["invoice_reissue_identical"] = True


def run_demo(stack: Stack, report: dict[str, Any]) -> None:
    phase(report, "check local Docker project ownership and fixed loopback ports")
    stack.preflight()
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pg_pass, migrate_pass, serve_pass, rabbit_pass, minio_pass, device_pass = (
        secrets.token_hex(24) for _ in range(6)
    )
    pg_user, pg_db, rabbit_user = "demo_bootstrap", "herbie_demo", "demo_broker"
    minio_user = (
        f"demo{secrets.token_hex(10)}"  # DynamoDB Local requires an alphanumeric access key.
    )
    local_options = (
        f"?hostaddr={LOOPBACK}&sslmode=disable&gssencmode=disable"
        "&connect_timeout=5&options=-cstatement_timeout%3D5000"
    )

    def local_db_url(user: str, password: str) -> str:
        return f"postgresql://{user}:{password}@{LOOPBACK}:5432/{pg_db}{local_options}"

    bootstrap_url = local_db_url(pg_user, pg_pass)
    stack.env.update(
        POSTGRES_USER=pg_user,
        POSTGRES_DB=pg_db,
        POSTGRES_PASSWORD=pg_pass,
        RABBITMQ_DEFAULT_USER=rabbit_user,
        RABBITMQ_DEFAULT_PASS=rabbit_pass,
        MINIO_ROOT_USER=minio_user,
        MINIO_ROOT_PASSWORD=minio_pass,
        AWS_ACCESS_KEY_ID=minio_user,
        AWS_SECRET_ACCESS_KEY=minio_pass,
        HERBIE_DATABASE_URL=f"postgresql://{SERVING_ROLE}:{serve_pass}@postgres:5432/{pg_db}",
        HERBIE_AMQP_URL=f"amqp://{rabbit_user}:{rabbit_pass}@rabbitmq:5672/%2F",
        HERBIE_ENVIRONMENT="clean-stack-demo",
        HERBIE_OIDC_ISSUER=ISSUER,
        HERBIE_OIDC_AUDIENCE=AUDIENCE,
        HERBIE_OIDC_PUBLIC_KEY=signing_key.public_key()
        .public_bytes(
            Encoding.PEM,
            PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii"),
        HERBIE_DYNAMODB_TELEMETRY_TABLE=TABLE,
        HERBIE_S3_BUCKET=BUCKET,
        HERBIE_ARCHIVE_FLUSH_INTERVAL_SECONDS="1",
    )
    phase(report, "start pinned PostgreSQL, RabbitMQ, DynamoDB Local and MinIO")
    stack.owned = True  # From here on even a partially successful up must be cleaned up.
    stack.compose(
        "start infrastructure",
        "up",
        "--detach",
        "--wait",
        "--wait-timeout",
        "120",
        *INFRA,
        timeout=300,
    )

    rabbit_auth = base64.b64encode(f"{rabbit_user}:{rabbit_pass}".encode()).decode("ascii")

    def rabbit(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        _, payload = http(
            15672,
            method,
            "/api" + path,
            headers={"Authorization": f"Basic {rabbit_auth}"},
            body=body,
            statuses=(200,) if method == "GET" else (201, 204),
        )
        return json.loads(payload) if payload else {}

    def postgres_ready() -> datetime:
        with psycopg.connect(bootstrap_url) as db:
            return database_clock(db)

    phase(report, "apply migrations, seed one tenant and grant exact MQTT device permissions")
    wait_for("PostgreSQL TCP bootstrap login", postgres_ready)
    process(
        [sys.executable, "-m", "herbie.tenancy.migrate", "--provision"],
        stack.env
        | {
            "HERBIE_BOOTSTRAP_DATABASE_URL": bootstrap_url,
            "HERBIE_MIGRATION_DATABASE_URL": local_db_url(MIGRATION_ROLE, migrate_pass),
            "HERBIE_DATABASE_URL": local_db_url(SERVING_ROLE, serve_pass),
        },
        "herbie-db-migrate --provision",
        45,
    )
    with psycopg.connect(bootstrap_url) as db:
        migrations = db.execute(
            "SELECT version FROM herbie_migrations.schema_migrations ORDER BY version"
        )
        report["observed"]["migrations"] = [row[0] for row in migrations]
        publication = next(
            generate_scenario(
                Scenario(
                    tenants=1,
                    chargers_per_tenant=1,
                    rounds=1,
                    interval_seconds=1,
                    seed=stack.name,
                    starts_at=database_clock(db) - timedelta(seconds=2),
                )
            )
        )
        publication = SimulatedPublication(
            publication.topic,
            publication.event.model_copy(
                update={
                    "payload": TelemetryPayload(
                        cumulative_energy_wh=BASELINE_WH,
                        power_w=0,
                        status=ChargerStatus.AVAILABLE,
                    ),
                }
            ),
        )
        tenant, charger = publication.event.tenant_id, publication.event.charger_id
        principal = uuid4()
        db.execute(
            "INSERT INTO control.tenants (tenant_id, name) VALUES (%s, %s)",
            (tenant, "Demo operator"),
        )
        db.execute(
            "INSERT INTO control.principals (principal_id, issuer, subject) VALUES (%s, %s, %s)",
            (principal, ISSUER, SUBJECT),
        )
        db.execute(
            "INSERT INTO control.memberships (tenant_id, principal_id, access_role, active) "
            "VALUES (%s, %s, 'admin', true)",
            (tenant, principal),
        )

    device_user, client_id = f"device-{charger}", f"herbie-{charger}"
    topic_prefix = f"herbie/v1/tenants/{tenant}/chargers/{charger}"
    command_topic, ack_topic = f"{topic_prefix}/down/commands", f"{topic_prefix}/up/control/ack"
    wait_for("RabbitMQ management API", lambda: rabbit("GET", "/overview"))
    queue = re.escape(f"mqtt-subscription-{client_id}qos1")
    resources = rf"\A(?:amq\.topic|{queue})\z"
    rabbit("PUT", f"/users/{device_user}", {"password": device_pass, "tags": ""})
    rabbit(
        "PUT",
        f"/permissions/%2F/{device_user}",
        {
            "configure": rf"\A{queue}\z",
            "read": resources,
            "write": resources,
        },
    )
    telemetry, ack, command = (
        re.escape(topic.replace("/", "."))
        for topic in (
            publication.topic,
            ack_topic,
            command_topic,
        )
    )
    rabbit(
        "PUT",
        f"/topic-permissions/%2F/{device_user}",
        {
            "exchange": "amq.topic",
            "write": rf"\A(?:{telemetry}|{ack})\z",
            "read": rf"\A{command}\z",
        },
    )
    stack.env["HERBIE_REGISTERED_DEVICES"] = json.dumps([f"{tenant}/{charger}"])

    phase(report, "build app and control profiles and wait for real worker readiness")
    aws = {
        "region_name": REGION,
        "aws_access_key_id": minio_user,
        "aws_secret_access_key": minio_pass,
        "config": Config(
            connect_timeout=3,
            read_timeout=5,
            retries={"total_max_attempts": 1},
            proxies={},
            ignore_configured_endpoint_urls=True,
            s3={"addressing_style": "path"},
        ),
    }
    with (
        closing(
            boto3.client("dynamodb", endpoint_url=f"http://{LOOPBACK}:8001", **aws)
        ) as dynamodb,
        closing(boto3.client("s3", endpoint_url=f"http://{LOOPBACK}:9000", **aws)) as s3,
        psycopg.connect(
            bootstrap_url,
            autocommit=True,
            options="-c statement_timeout=5000 -c default_transaction_read_only=on",
        ) as db,
    ):
        wait_for("DynamoDB Local", dynamodb.list_tables)
        wait_for("MinIO", s3.list_buckets)
        stack.compose(
            "build and start app and control",
            "up",
            "--build",
            "--detach",
            "--wait",
            "--wait-timeout",
            "120",
            *APP[:-1],
            timeout=600,
        )
        for name in (TELEMETRY_QUEUE, CONTROL_QUEUE):
            queue_path = f"/queues/%2F/{quote(name, safe='')}"

            def consumer_count(path: str = queue_path) -> int | None:
                count = rabbit("GET", path).get("consumers")
                return count if type(count) is int and count > 0 else None

            report["observed"].setdefault("broker_consumers", {})[name] = wait_for(
                name, consumer_count
            )

        # Start the archive role after telemetry has initialized the shared DynamoDB table and TTL.
        stack.compose(
            "start archive worker",
            "up",
            "--build",
            "--detach",
            "--wait",
            "--wait-timeout",
            "60",
            "archive-worker",
            timeout=150,
        )

        def archive_bucket_ready() -> bool | None:
            buckets = s3.list_buckets().get("Buckets", [])
            return True if any(bucket["Name"] == BUCKET for bucket in buckets) else None

        wait_for("archive-worker bucket bootstrap", archive_bucket_ready)
        exercise(
            report,
            publication,
            signing_key,
            db,
            dynamodb,
            s3,
            device_user,
            device_pass,
            client_id,
            command_topic,
            ack_topic,
        )


def interrupt(_signal: int, _frame: object) -> None:
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--evidence",
        type=Path,
        default=ROOT / "artifacts/raw/clean-stack-demo.json",
        help="output JSON path (default: artifacts/raw/clean-stack-demo.json)",
    )
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, interrupt)
    start = time.monotonic()
    report: dict[str, Any] = {
        "schema_version": 1,
        "started_at": datetime.now(UTC).isoformat(),
        "observed": {},
        "scope": {
            "dashboard": "HTTP only; no browser or React execution",
            "identity": "local RS256 fixture",
        },
        "cleanup": "not_started",
    }
    with TemporaryDirectory(prefix="herbie-clean-demo-") as directory:
        stack = Stack(Path(directory))
        report["project"] = stack.name
        # Host SDKs must not pick up unrelated database or AWS profiles or an MQTT proxy.
        for name in tuple(os.environ):
            if name.upper().startswith(("PG", "AWS_")):
                del os.environ[name]
        os.environ.update(
            AWS_EC2_METADATA_DISABLED="true",
            AWS_CONFIG_FILE=str(Path(directory) / "empty.env"),
            AWS_SHARED_CREDENTIALS_FILE=str(Path(directory) / "empty.env"),
            NO_PROXY=LOOPBACK,
            no_proxy=LOOPBACK,
        )
        try:
            run_demo(stack, report)
        except (Exception, KeyboardInterrupt) as error:
            report["failure"] = {"stage": report["last_stage"], "diagnostic": diagnostic(error)}
        finally:
            if stack.owned:
                with suppress(Exception, KeyboardInterrupt):
                    phase(report, "remove only the disposable demo project")
                    if report.get("failure", {}).get("diagnostic") not in (
                        None,
                        "KeyboardInterrupt",
                    ):
                        report["service_states_before_teardown"] = stack.states()
                try:
                    stack.down()
                    report["cleanup"] = "removed"
                except (Exception, KeyboardInterrupt) as error:
                    report["cleanup"] = "failed"
                    report["cleanup_diagnostic"] = diagnostic(error)

    report["status"] = (
        "failed" if "failure" in report or report["cleanup"] != "removed" else "passed"
    )
    report["duration_seconds"] = round(time.monotonic() - start, 3)
    if failure := report.get("failure"):
        print(f"Demo failed at {failure['stage']}: {failure['diagnostic']}", file=sys.stderr)
        if states := report.get("service_states_before_teardown"):
            print(f"Service states before teardown: {json.dumps(states)}", file=sys.stderr)
    if report["cleanup"] == "failed":
        print(f"Cleanup failed for {stack.name}: {report['cleanup_diagnostic']}", file=sys.stderr)
    try:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        print(f"Could not write demo evidence ({diagnostic(error)})", file=sys.stderr)
        return 1
    print(f"Demo {report['status']}. Observed evidence: {args.evidence}", flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
