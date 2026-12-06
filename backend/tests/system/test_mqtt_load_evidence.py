"""Opt-in hosted load evidence for H.E.R.B.I.E.'s disposable loopback stack."""

from __future__ import annotations

import asyncio
import base64
import errno
import json
import math
import os
import platform
import re
import secrets
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import asynccontextmanager, closing, suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection, HTTPException
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import BotoCoreError
from mqtt_load_wire import HOST, LoadClient, Transmission

from herbie.telemetry.contracts import ChargerStatus, MessageType, TelemetryEvent, TelemetryPayload
from herbie.telemetry.rabbitmq import DEAD_LETTER_QUEUE, RETRY_QUEUE, TELEMETRY_QUEUE
from herbie.telemetry.topic import TelemetryTopic

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from mypy_boto3_dynamodb import DynamoDBClient

pytestmark = [
    pytest.mark.system,
    pytest.mark.skipif(
        os.environ.get("HERBIE_RUN_MQTT_LOAD_EVIDENCE") != "1",
        reason="set HERBIE_RUN_MQTT_LOAD_EVIDENCE=1 on the isolated Linux Compose stack",
    ),
]

type Json = dict[str, Any]

ROOT = Path(__file__).resolve().parents[3]
PROJECT = "herbie-mqtt-load"
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
ADMIN = "herbie"
LOCAL_PASSWORD = "local_only"
DYNAMODB = f"http://{HOST}:8001"
REGION = "us-east-1"
SEED = "herbie-mqtt-load-v1"
BOOT_TIME = datetime(2025, 1, 1, tzinfo=UTC)
TICKS_PER_SECOND = 20
SAMPLE_PERIOD = 5
CONNECT_HOLD = 30
PUBLISHER_COUNT = 96
PUBACK_DRAIN = 12
RECOVERY_PAUSE = 10
QUEUES = (TELEMETRY_QUEUE, RETRY_QUEUE, DEAD_LETTER_QUEUE)
QUEUE_FIELDS = ("messages", "messages_ready", "messages_unacknowledged")
LATENCY_FIELDS = (
    "publish_to_puback",
    "publish_to_accepted_receipt",
    "queue_age_proxy_publish_to_worker_ingress",
)
AWS_LOCAL = {
    "AWS_ACCESS_KEY_ID": "herbie",
    "AWS_SECRET_ACCESS_KEY": "local_only_change_me",
    "AWS_EC2_METADATA_DISABLED": "true",
    "AWS_CONFIG_FILE": "/dev/null",
    "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
}


@dataclass(frozen=True, slots=True)
class Arm:
    name: str
    seconds: int
    streams: tuple[tuple[int | None, int], ...]
    drain_seconds: int
    scan_seconds: int


ARMS = {
    "smoke": (Arm("smoke", 10, ((None, 60),), 45, 45),),
    "sustained": (Arm("sustained", 1800, ((None, 200),), 600, 480),),
    "peak": (Arm("peak", 300, ((None, 1000),), 600, 480),),
    "recovery": (Arm("recovery", 120, ((None, 200),), 180, 90),),
    "hot-tenant": (
        Arm("control-only", 120, ((0, 20),), 120, 90),
        Arm("with-hot", 120, ((0, 20), (1, 180)), 180, 90),
    ),
}


@dataclass(frozen=True, slots=True)
class Device:
    index: int
    tenant: int
    tenant_id: UUID
    charger_id: UUID
    boot_id: UUID
    topic: str
    pk: str

    @property
    def client_id(self) -> str:
        return f"herbie-{self.charger_id}"


def fleet(profile: str, count: int) -> list[Device]:
    namespace = uuid5(NAMESPACE_URL, f"{SEED}:{profile}")
    tenants = [uuid5(namespace, f"tenant:{index}") for index in range(3)]
    devices = []
    for index in range(count):
        tenant_index = index % len(tenants)
        tenant = tenants[tenant_index]
        charger = uuid5(tenant, f"charger:{index // len(tenants)}")
        devices.append(
            Device(
                index,
                tenant_index,
                tenant,
                charger,
                uuid5(charger, "boot:0"),
                TelemetryTopic.for_device(tenant, charger),
                f"TENANT#{tenant}#CHARGER#{charger}#CONNECTOR#0001",
            )
        )
    return devices


@dataclass(slots=True)
class Offer:
    device: Device
    message_id: UUID
    sequence: int
    tick: int
    tx: Transmission = field(default_factory=Transmission)
    received_epoch: float | None = None
    accepted_epoch: float | None = None
    accepted_worker: int | None = None
    duplicates_observed: int = 0

    def payload(self) -> bytes:
        power = 7000 + (self.device.index * 911) % 15000
        occurred = BOOT_TIME + timedelta(seconds=self.sequence + 1)
        event = TelemetryEvent(
            schema_version="1.0",
            message_id=self.message_id,
            message_type=MessageType.TELEMETRY_REPORTED,
            occurred_at=occurred,
            sent_at=occurred + timedelta(milliseconds=25),
            boot_id=self.device.boot_id,
            boot_started_at=BOOT_TIME,
            sequence=self.sequence,
            tenant_id=self.device.tenant_id,
            charger_id=self.device.charger_id,
            connector_id=1,
            payload=TelemetryPayload(
                cumulative_energy_wh=power * (self.sequence + 1) // 3600,
                power_w=power,
                status=ChargerStatus.CHARGING,
                voltage_v=230,
                current_ma=power * 1000 // 230,
            ),
        )
        return event.model_dump_json(exclude_none=True).encode()


def docker(*args: str, timeout: int = 10) -> str:
    env = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}
    try:
        return subprocess.run(
            [*DOCKER, *args], capture_output=True, check=True, text=True, timeout=timeout, env=env
        ).stdout
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f"local Docker command failed: {error.stderr.strip()}") from error


def containers() -> dict[str, Json]:
    services = {
        "rabbitmq": {1883: 1883, 5672: 5672, 15672: 15672, 15692: 15692},
        "dynamodb": {8000: 8001},
    }
    result = {}
    for service, ports in services.items():
        ids = docker(
            "compose",
            "--env-file",
            "/dev/null",
            "-f",
            str(ROOT / "compose.yaml"),
            "-p",
            PROJECT,
            "ps",
            "-q",
            service,
        ).split()
        assert len(ids) == 1, f"start only the isolated {PROJECT} Compose stack ({service})"
        info = json.loads(docker("inspect", ids[0]))[0]
        labels = info["Config"]["Labels"]
        assert labels["com.docker.compose.project"] == PROJECT
        assert labels["com.docker.compose.service"] == service and info["State"]["Running"]
        for container_port, host_port in ports.items():
            assert info["NetworkSettings"]["Ports"][f"{container_port}/tcp"] == [
                {"HostIp": HOST, "HostPort": str(host_port)}
            ], f"expected only the Compose loopback binding for {service}:{host_port}"
        result[service] = {"id": info["Id"], "image": info["Config"]["Image"]}
    return result


def rabbit(path: str, method: str = "GET", body: Json | None = None) -> Json:
    admin = base64.b64encode(f"{ADMIN}:{LOCAL_PASSWORD}".encode()).decode()
    with closing(HTTPConnection(HOST, 15672, timeout=3)) as connection:
        connection.request(
            method,
            f"/api{path}",
            body=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Basic {admin}", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise RuntimeError(f"RabbitMQ API {method} {path}: HTTP {response.status}")
        data = response.read()
    decoded: Json = json.loads(data) if data else {}
    return decoded


def wait_for_services(db: DynamoDBClient) -> None:
    deadline = time.monotonic() + 45
    while True:
        try:
            rabbit("/overview")
            tables = db.list_tables(Limit=1)["TableNames"]
        except (BotoCoreError, HTTPException, OSError, RuntimeError) as error:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"loopback services not ready: {error}") from error
            time.sleep(1)
        else:
            assert not tables, "use fresh DynamoDB Local volumes"
            return


def provision(username: str, password: str, topics: Iterable[str]) -> None:
    routes = [re.escape(topic.replace("/", ".")) for topic in topics]
    deny = r"\A\z"
    rabbit(f"/users/{username}", "PUT", {"password": password, "tags": ""})
    rabbit(
        f"/permissions/%2F/{username}",
        "PUT",
        {"configure": deny, "write": r"\Aamq\.topic\z", "read": r"\Aamq\.topic\z"},
    )
    rabbit(
        f"/topic-permissions/%2F/{username}",
        "PUT",
        {
            "exchange": "amq.topic",
            "write": rf"\A(?:{'|'.join(routes)})\z" if routes else deny,
            "read": deny,
        },
    )


def queue_gauges() -> Json:
    queues = {}
    for name in QUEUES:
        state = rabbit(f"/queues/%2F/{name}")
        gauges = {key: state[key] for key in (*QUEUE_FIELDS, "consumers")}
        if any(type(value) is not int or value < 0 for value in gauges.values()):
            raise ValueError(f"invalid queue gauges for {name}")
        queues[name] = gauges
    return queues


def broker_stats(broker: str) -> Json:
    raw = json.loads(docker("stats", "--no-stream", "--format", "{{json .}}", broker))
    memory, cap = raw["MemUsage"].split(" / ")

    def bytes_from(display: str) -> int:
        match = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]iB|B)", display)
        if match is None:
            raise ValueError(f"unparseable Docker memory: {display}")
        scale = ("B", "KiB", "MiB", "GiB", "TiB").index(match[2])
        return round(math.ldexp(float(match[1]), 10 * scale))

    cpu = float(raw["CPUPerc"].removesuffix("%"))
    used, limit = bytes_from(memory), bytes_from(cap)
    if not math.isfinite(cpu) or cpu < 0 or used <= 0 or limit <= 0:
        raise ValueError("invalid Docker broker CPU or memory metrics")
    return {"cpu_percent": cpu, "memory_bytes": used, "memory_limit_bytes": limit, "raw": raw}


def generator_stats() -> Json:
    if sys.platform == "linux":
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        return {
            "fd_soft": soft,
            "fd_hard": hard,
            "open_fds": len(os.listdir("/proc/self/fd")),
            "process_cpu_seconds": time.process_time(),
            "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        }
    raise RuntimeError("generator metrics require Linux")


async def sleep_until(deadline: float) -> None:
    await asyncio.sleep(max(0, deadline - time.monotonic()))
    while (remaining := deadline - time.monotonic()) > 0:
        await asyncio.sleep(remaining)


async def until(predicate: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.1)
    return True


async def capture(call: Callable[[], Json]) -> Json:
    try:
        value = await asyncio.to_thread(call)
        return {"at_s": time.monotonic(), "value": value}
    except Exception as error:
        return {"at_s": time.monotonic(), "error": f"{type(error).__name__}: {error}"}


async def sample(
    broker: str, clients: list[LoadClient], output: list[Json], *, queues: bool
) -> None:
    while True:
        start = time.monotonic()
        reading = {
            "started_at_s": start,
            "epoch_minus_monotonic_s": time.time() - start,
            "generator": generator_stats(),
            "active_clients": sum(client.active for client in clients),
            "publish_in_flight": sum(len(client.pending) for client in clients),
        }
        if queues:
            reading["broker"], reading["queues"] = await asyncio.gather(
                capture(lambda: broker_stats(broker)), capture(queue_gauges)
            )
        else:
            reading["broker"] = await capture(lambda: broker_stats(broker))
        output.append(reading)
        await sleep_until(start + SAMPLE_PERIOD)


async def cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


@asynccontextmanager
async def client_pool(clients: list[LoadClient]) -> AsyncIterator[None]:
    async def heartbeat() -> None:
        while True:
            now = time.monotonic()
            for client in clients:
                client.tick(now)
            await asyncio.sleep(0.25)

    task = asyncio.create_task(heartbeat())
    try:
        yield
    finally:
        await cancel(task)
        await asyncio.gather(*(client.close() for client in clients))


async def connect_fleet(
    devices: list[Device], clients: list[LoadClient], users: dict[int, tuple[str, str]]
) -> Json:
    resources = generator_stats()
    limit = resources["fd_soft"]
    # Reserve descriptors for the event loop, Docker/API sampling and evidence files.
    budget = len(clients)
    if limit >= 0:
        budget = max(0, min(budget, limit - resources["open_fds"] - 64))
    semaphore = asyncio.Semaphore(96)

    async def connect(device: Device, client: LoadClient) -> None:
        async with semaphore:
            await client.connect(*users[device.tenant if device.tenant in users else -1])

    start = time.monotonic()
    try:
        async with asyncio.timeout(75):
            await asyncio.gather(
                *(
                    connect(device, client)
                    for device, client in zip(devices[:budget], clients[:budget], strict=True)
                )
            )
    except TimeoutError:
        for client in clients[:budget]:
            if not client.active and client.error is None:
                client.fail(TimeoutError("connection ramp deadline"))
    return {
        "generator_at_ramp_start": resources,
        "generator_fd_budget": budget,
        "skipped_by_generator_fd_budget": len(clients) - budget,
        "generator_fd_errors": sum(
            client.errno in {errno.EMFILE, errno.ENFILE} for client in clients
        ),
        "ramp_seconds": time.monotonic() - start,
        "attempted": sum(client.started_at is not None for client in clients),
        "successful_connacks": sum(client.connected_at is not None for client in clients),
    }


def percentiles(values: Iterable[float]) -> Json:
    ordered = sorted(values)
    size = len(ordered)
    return {
        "samples": size,
        "negative_samples": sum(value < 0 for value in ordered),
        **{
            f"p{q}_ms": 1000 * ordered[math.ceil(q * size / 100) - 1] if size else None
            for q in (50, 95, 99)
        },
    }


def require_sampling(samples: list[Json], start: float, end: float, failures: list[str]) -> None:
    missing = sum(
        any("error" in row[key] for key in ("broker", "queues") if key in row) for row in samples
    )
    if missing:
        failures.append(f"{missing} samples missing required broker resources or queue metrics")
    timestamps = [row["started_at_s"] for row in samples if start <= row["started_at_s"] < end]
    points = [start, *timestamps, end]
    if len(timestamps) < 2 or any(b - a > 2 * SAMPLE_PERIOD + 2 for a, b in pairwise(points)):
        failures.append("insufficient resource/queue sample coverage in the measurement window")


def client_rows(devices: list[Device], clients: list[LoadClient]) -> Iterator[Json]:
    for device, client in zip(devices, clients, strict=True):
        yield {
            "device": device.index,
            "client_id": client.client_id,
            "connect_started_at_s": client.started_at,
            "connack_at_s": client.connected_at,
            "connack_reason": client.connack_reason,
            "failed_at_s": client.failed_at,
            "closed_at_s": client.closed_at,
            "disconnect_reason": client.disconnect_reason,
            "confirmed_ping_sent_at_s": client.confirmed_ping_sent_at,
            "errno": client.errno,
            "error": client.error,
        }


async def connections(
    broker: str, devices: list[Device], users: dict[int, tuple[str, str]], trial: Json
) -> None:
    clients = [LoadClient(device.client_id) for device in devices]
    samples: list[Json] = trial["samples"]
    failures: list[str] = trial["failures"]
    sampler = asyncio.create_task(sample(broker, clients, samples, queues=False))
    try:
        async with client_pool(clients):
            trial["generator_ramp"] = await connect_fleet(devices, clients, users)
            start = time.monotonic()
            end = start + CONNECT_HOLD
            at_start = [client for client in clients if client.active]
            await sleep_until(end)
            await until(
                lambda: all(
                    not client.active or (client.confirmed_ping_sent_at or 0) >= end
                    for client in at_start
                ),
                12,
            )
            held = [client for client in at_start if (client.confirmed_ping_sent_at or 0) >= end]
            verified_at = time.monotonic()
            overlap = 0
            peak = 0
            edges: list[tuple[float, int]] = []
            for client in clients:
                if client.connected_at is not None:
                    edges.extend(((client.connected_at, 1), (client.failed_at or verified_at, -1)))
            for _, delta in sorted(edges):
                overlap += delta
                peak = max(peak, overlap)
            trial.update(
                {
                    "hold_start_s": start,
                    "hold_end_s": end,
                    "hold_verified_at_s": verified_at,
                    "hold_seconds": CONNECT_HOLD,
                    "active_at_hold_start": len(at_start),
                    "peak_client_observed_overlap": peak,
                    "sessions_confirmed_through_hold": len(held),
                    "connect_latency": percentiles(
                        client.connected_at - client.started_at
                        for client in clients
                        if client.connected_at is not None and client.started_at is not None
                    ),
                }
            )
            tenant_by_client = {device.client_id: str(device.tenant_id) for device in devices}
            trial["held_by_tenant"] = dict(
                Counter(tenant_by_client[client.client_id] for client in held)
            )
            require_sampling(samples, start, end, failures)
        if len(held) != len(devices) or any(client.error for client in clients):
            failures.append("connection hold incomplete; see generator and session outcomes")
    finally:
        await cancel(sampler)
        trial["clients"] = list(client_rows(devices, clients))


def epoch(value: str) -> float:
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("evidence timestamp has no UTC offset")
    return stamp.timestamp()


@dataclass(slots=True)
class Worker:
    process: subprocess.Popen[bytes]
    log: Path
    restarted: bool


def start_worker(scratch: Path, table: str, devices: list[Device], *, restarted: bool) -> Worker:
    log = scratch / f"{table}-worker-{int(restarted)}.log"
    env = {
        **AWS_LOCAL,
        "HERBIE_ENVIRONMENT": "mqtt-load-evidence",
        "HERBIE_WORKER_ROLE": "telemetry",
        "HERBIE_LOG_LEVEL": "INFO",
        "HERBIE_AMQP_URL": f"amqp://{ADMIN}:{LOCAL_PASSWORD}@{HOST}:5672/%2F",
        "HERBIE_DYNAMODB_ENDPOINT": DYNAMODB,
        "HERBIE_DYNAMODB_REGION": REGION,
        "HERBIE_DYNAMODB_TELEMETRY_TABLE": table,
        "HERBIE_REGISTERED_DEVICES": json.dumps(
            [f"{device.tenant_id}/{device.charger_id}" for device in devices]
        ),
    }
    # Run outside the checkout so .env cannot change the role, endpoints, or credentials.
    with log.open("wb") as output:
        process = subprocess.Popen(
            [sys.executable, "-u", "-m", "herbie.worker"],
            cwd=scratch,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    return Worker(process, log, restarted)


def json_event(line: bytes) -> Json:
    try:
        value = json.loads(line)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def worker_ready(worker: Worker) -> float:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        code = worker.process.poll()
        if code is not None:
            raise RuntimeError(f"telemetry worker exited before readiness: {code}")
        with worker.log.open("rb") as log:
            lines = log.read(65_536).splitlines()
        for line in lines:
            event = json_event(line)
            if event.get("event") == "telemetry_consumer_started":
                return epoch(event["timestamp"])
        await asyncio.sleep(0.1)
    raise TimeoutError("no telemetry_consumer_started receipt in 60 seconds")


def stop_worker(worker: Worker) -> int:
    process = worker.process
    if process.poll() is None:
        process.terminate()
    try:
        return process.wait(timeout=35)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait(timeout=5)


def sigkill_exit_code() -> int:
    if sys.platform == "linux":
        return -signal.SIGKILL
    raise RuntimeError("the worker kill drill requires Linux")


async def clean_queues() -> Json:
    deadline = time.monotonic() + 25
    while True:
        result = await capture(queue_gauges)
        queues = result.get("value")
        if queues is not None and queues[TELEMETRY_QUEUE]["consumers"] == 1:
            if all(gauges[field] == 0 for gauges in queues.values() for field in QUEUE_FIELDS):
                return result
            raise RuntimeError("experiment queues are not empty; use fresh Compose volumes")
        if time.monotonic() >= deadline:
            raise RuntimeError(f"initial queue gauges or exclusive consumer unavailable: {result}")
        await asyncio.sleep(1)


async def confirm_drain(samples: list[Json], after: float, seconds: int, worker: Worker) -> Json:
    deadline = after + seconds
    observed_empty_since = None
    index = 0
    while True:
        if worker.process.poll() is not None:
            raise RuntimeError(f"telemetry worker exited during drain: {worker.process.returncode}")
        for sample_row in samples[index:]:
            sample_at = sample_row["started_at_s"]
            queue_read = sample_row["queues"]
            if not after <= sample_at <= queue_read["at_s"] <= deadline:
                continue
            queues = queue_read.get("value")
            if (
                queues is None
                or queues[TELEMETRY_QUEUE]["consumers"] != 1
                or any(
                    queues[name][field] != 0
                    for name in (TELEMETRY_QUEUE, RETRY_QUEUE)
                    for field in QUEUE_FIELDS
                )
            ):
                observed_empty_since = None
                continue
            observed_empty_since = observed_empty_since or sample_at
            if sample_at - observed_empty_since >= 10:
                return {
                    "empty_confirmed": True,
                    "first_empty_sample_s": observed_empty_since,
                    "confirmed_at_s": queue_read["at_s"],
                    "final_gauges": queues,
                }
        index = len(samples)
        if time.monotonic() >= deadline:
            return {"empty_confirmed": False, "deadline_s": deadline}
        await asyncio.sleep(0.2)


async def pace(
    arm: Arm,
    devices: list[Device],
    clients: list[LoadClient],
    start: float,
    offers: dict[str, Offer],
) -> None:
    streams = [
        (rate // TICKS_PER_SECOND, [d for d in devices if tenant is None or d.tenant == tenant])
        for tenant, rate in arm.streams
    ]
    for tick in range(arm.seconds * TICKS_PER_SECOND):
        await sleep_until(start + tick / TICKS_PER_SECOND)
        deadline = start + (tick + 1) / TICKS_PER_SECOND
        for count, eligible in streams:
            for ordinal in range(tick * count, (tick + 1) * count):
                sequence, slot = divmod(ordinal, len(eligible))
                device = eligible[slot]
                message_id = uuid5(device.boot_id, f"telemetry:{sequence}")
                offer = Offer(device, message_id, sequence, tick)
                offers[str(message_id)] = offer
                if time.monotonic() < deadline:
                    offer.tx = clients[device.index].publish(
                        device.topic, offer.payload(), deadline
                    )
                else:
                    offer.tx.error = "scheduler_miss"
    await sleep_until(start + arm.seconds)


async def disrupt_worker(
    start: float,
    midpoint: float,
    db: DynamoDBClient,
    table: str,
    scratch: Path,
    devices: list[Device],
    clients: list[LoadClient],
    offers: dict[str, Offer],
    workers: list[Worker],
    fault: Json,
) -> None:
    await sleep_until(start + 15)
    original = next(iter(offers.values()))
    fault["replay_message_id"] = str(original.message_id)
    try:
        existing = await asyncio.to_thread(
            db.get_item,
            TableName=table,
            Key={"pk": {"S": original.device.pk}, "sk": {"S": f"EVENT#{original.message_id}"}},
            ProjectionExpression="received_at",
            ConsistentRead=True,
        )
        fault["prefault_read_at_s"] = time.monotonic()
        fault["prefault_store_received_epoch"] = epoch(existing["Item"]["received_at"]["S"])
    except Exception as error:
        fault["prefault_read_error"] = f"{type(error).__name__}: {error}"
    await sleep_until(midpoint)
    process = workers[-1].process
    if process.poll() is not None:
        raise RuntimeError("telemetry worker exited before the injected fault")
    fault["kill_requested_at_s"] = time.monotonic()
    fault["kill_schedule_lateness_s"] = fault["kill_requested_at_s"] - midpoint
    process.kill()
    fault["killed_exit_code"] = await asyncio.to_thread(process.wait, timeout=8)
    exited = time.monotonic()
    fault["dead_at_s"] = exited
    device = original.device
    replay = clients[device.index].publish(device.topic, original.payload(), exited + 1)
    await sleep_until(exited + RECOVERY_PAUSE)
    fault["replacement_launch_at_s"] = time.monotonic()
    worker = start_worker(scratch, table, devices, restarted=True)
    workers.append(worker)
    try:
        fault["replacement_ready_epoch"] = await worker_ready(worker)
    finally:
        fault["replay_transport"] = asdict(replay)


async def probe_tenant_acl(
    midpoint: float, devices: list[Device], users: dict[int, tuple[str, str]], probe: Json
) -> None:
    await sleep_until(midpoint)
    device = next(device for device in devices if device.tenant == 0)
    offer = Offer(device, uuid5(device.boot_id, "denied-hot-to-control"), 1_000_000, -1)
    client = LoadClient(f"{device.client_id}-denial-probe")
    try:
        await client.connect(*users[1])
        tx = client.publish(device.topic, offer.payload(), time.monotonic() + 1)
        await until(lambda: tx.puback_at is not None or not client.active, 6)
    finally:
        await client.close()
    probe.update(
        {
            "message_id": str(offer.message_id),
            "publishing_tenant_role": "hot",
            "target_control_device": device.index,
            "connack_reason": client.connack_reason,
            "disconnect_reason": client.disconnect_reason,
            "client_error": client.error,
            "transport": asdict(tx),
            "explicitly_denied": tx.offered_at is not None
            and (tx.reason == 0x87 or (tx.reason is None and client.disconnect_reason == 0x87)),
        }
    )


def collect_receipts(
    workers: list[Worker], offers: dict[str, Offer], devices: list[Device]
) -> Json:
    report: Json = {
        "malformed_receipts": 0,
        "unexpected_receipts": 0,
        "repeated_accepts": 0,
        "unstructured_lines": 0,
        "duplicate_deliveries_observed": 0,
        "worker_errors": Counter(),
        "routed_worker_errors": {str(tenant): Counter() for tenant in range(3)},
    }
    route_tenant = {d.topic.replace("/", "."): str(d.tenant) for d in devices}
    for worker in workers:
        with worker.log.open("rb") as log:
            for line in log:
                event = json_event(line)
                if not event:
                    report["unstructured_lines"] += 1
                    if b'"telemetry_accepted"' in line:
                        report["malformed_receipts"] += 1
                    continue
                name = event.get("event")
                if name != "telemetry_accepted":
                    if event.get("level") in {"warning", "error", "critical"}:
                        report["worker_errors"][str(name)] += 1
                        routing_key = event.get("routing_key")
                        tenant = (
                            route_tenant.get(routing_key) if isinstance(routing_key, str) else None
                        )
                        if tenant is not None:
                            report["routed_worker_errors"][tenant][str(name)] += 1
                    continue
                message_id = event.get("message_id")
                offer = offers.get(message_id) if isinstance(message_id, str) else None
                if (
                    offer is None
                    or str(offer.device.tenant_id) != event.get("tenant_id")
                    or str(offer.device.charger_id) != event.get("charger_id")
                    or event.get("connector_id") != 1
                    or offer.tx.offered_at is None
                ):
                    report["unexpected_receipts"] += 1
                    continue
                try:
                    timestamp = epoch(event["timestamp"])
                except (KeyError, TypeError, ValueError):
                    report["malformed_receipts"] += 1
                    continue
                if event.get("disposition") == "accepted":
                    if offer.accepted_epoch is not None:
                        report["repeated_accepts"] += 1
                    else:
                        offer.accepted_epoch = timestamp
                        offer.accepted_worker = int(worker.restarted)
                elif event.get("disposition") == "duplicate":
                    offer.duplicates_observed += 1
                    report["duplicate_deliveries_observed"] += 1
                else:
                    report["malformed_receipts"] += 1
    return report


def reconcile_store(db: DynamoDBClient, table: str, offers: dict[str, Offer], seconds: int) -> Json:
    # Stop the sole writer before scanning: ConsistentRead alone is not a snapshot.
    start = time.monotonic()
    seen: set[str] = set()
    result: Json = {
        "complete": False,
        "pages": 0,
        "scanned_items": 0,
        "event_rows": 0,
        "duplicate_id_rows": 0,
        "unexpected_ids_or_partitions": 0,
        "unexpected_key_examples": [],
        "matched_offered_events": 0,
    }
    try:
        for page in db.get_paginator("scan").paginate(
            TableName=table,
            ConsistentRead=True,
            FilterExpression="#kind = :event",
            ExpressionAttributeNames={"#kind": "kind"},
            ExpressionAttributeValues={":event": {"S": "EVENT"}},
            ProjectionExpression="pk, sk, received_at",
        ):
            result["pages"] += 1
            result["scanned_items"] += page["ScannedCount"]
            result["event_rows"] += page["Count"]
            if page["Count"] != len(page["Items"]):
                raise ValueError("DynamoDB scan count does not match returned items")
            for item in page["Items"]:
                pk, sk = item["pk"]["S"], item["sk"]["S"]
                message = sk.removeprefix("EVENT#")
                if message in seen:
                    result["duplicate_id_rows"] += 1
                seen.add(message)
                offer = offers.get(message)
                if (
                    not sk.startswith("EVENT#")
                    or offer is None
                    or offer.tx.offered_at is None
                    or offer.device.pk != pk
                ):
                    result["unexpected_ids_or_partitions"] += 1
                    if len(result["unexpected_key_examples"]) < 10:
                        result["unexpected_key_examples"].append({"pk": pk, "sk": sk})
                elif offer.received_epoch is None:
                    offer.received_epoch = epoch(item["received_at"]["S"])
                    result["matched_offered_events"] += 1
            if time.monotonic() - start > seconds:
                raise TimeoutError("bounded store reconciliation expired")
        result["complete"] = True
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
    result["distinct_message_ids"] = len(seen)
    result["scan_seconds"] = time.monotonic() - start
    return result


def measure(offers: Iterable[Offer], start: float, offset: float, duration: int) -> Json:
    offered = pubacked = accepted = durable = duplicates = durable_without_receipt = 0
    writes_crossing_slot = 0
    errors: Counter[str] = Counter()
    series = {kind: [0] * duration for kind in ("scheduled", "offered", "pubacked", "accepted")}
    ack_times: list[float] = []
    accept_times: list[float] = []
    ingress_times: list[float] = []

    def bucket(kind: str, stamp: float) -> None:
        elapsed = stamp - start
        if 0 <= elapsed < duration:
            series[kind][int(elapsed)] += 1

    for offer in offers:
        tx = offer.tx
        series["scheduled"][offer.tick // TICKS_PER_SECOND] += 1
        if tx.error is not None:
            errors[tx.error] += 1
        if tx.offered_at is None or tx.offered_epoch is None or tx.write_finished_at is None:
            continue
        offered += 1
        if tx.write_finished_at >= start + (offer.tick + 1) / TICKS_PER_SECOND:
            writes_crossing_slot += 1
        bucket("offered", tx.write_finished_at)
        if tx.puback_at is not None and tx.reason == 0:
            pubacked += 1
            bucket("pubacked", tx.puback_at)
            ack_times.append(tx.puback_at - tx.offered_at)
        if offer.accepted_epoch is not None:
            accepted += 1
            bucket("accepted", offer.accepted_epoch - offset)
            accept_times.append(offer.accepted_epoch - tx.offered_epoch)
        if offer.received_epoch is not None:
            durable += 1
            durable_without_receipt += offer.accepted_epoch is None
            ingress_times.append(offer.received_epoch - tx.offered_epoch)
        duplicates += offer.duplicates_observed

    return {
        "scheduled": sum(series["scheduled"]),
        "offered": offered,
        "writes_crossing_slot_deadline": writes_crossing_slot,
        "success_pubacks": pubacked,
        "accepted_receipts": accepted,
        "matched_durable_events": durable,
        "durable_events_without_accepted_receipt": durable_without_receipt,
        "duplicate_deliveries_observed": duplicates,
        "transport_errors": dict(errors),
        "observed_per_second_in_window": {
            kind: sum(counts) / duration for kind, counts in series.items()
        },
        "one_second_buckets_in_window": series,
        "publish_to_puback": percentiles(ack_times),
        "publish_to_accepted_receipt": percentiles(accept_times),
        "queue_age_proxy_publish_to_worker_ingress": percentiles(ingress_times),
    }


def analyze_recovery(fault: Json, offers: dict[str, Offer], end: float, offset: float) -> bool:
    if not {"dead_at_s", "replacement_ready_epoch", "replay_transport"} <= fault.keys():
        return False
    dead: float = fault["dead_at_s"]
    ready: float = fault["replacement_ready_epoch"] - offset
    outage = [
        event
        for event in offers.values()
        if event.tx.offered_at is not None and dead <= event.tx.offered_at < ready
    ]
    first = min(
        (
            event.accepted_epoch
            for event in offers.values()
            if event.accepted_worker == 1 and event.accepted_epoch is not None
        ),
        default=None,
    )
    last_outage = max((event.accepted_epoch or 0 for event in outage), default=0)
    replayed = offers[fault["replay_message_id"]]
    stored_before = fault.get("prefault_store_received_epoch")
    unchanged = stored_before is not None and stored_before == replayed.received_epoch
    fault.update(
        {
            "worker_downtime_seconds": ready - dead,
            "time_to_first_replacement_accept_seconds": first - offset - dead if first else None,
            "offered_while_worker_down": len(outage),
            "pubacks_observed_while_worker_down": sum(
                event.tx.reason == 0
                and event.tx.puback_at is not None
                and dead <= event.tx.puback_at < ready
                for event in outage
            ),
            "outage_events_matched_in_store": sum(
                event.received_epoch is not None for event in outage
            ),
            "outage_events_with_accept_receipts": sum(
                event.accepted_epoch is not None for event in outage
            ),
            "time_from_exit_to_last_outage_accept_seconds": (
                last_outage - offset - dead if last_outage else None
            ),
            "replayed_event_received_at_unchanged": unchanged,
            "replay_id_app_duplicates_observed": replayed.duplicates_observed,
        }
    )
    return bool(
        fault["killed_exit_code"] == sigkill_exit_code()
        and fault.get("prefault_read_at_s", math.inf) < fault["kill_requested_at_s"]
        and fault["replacement_launch_at_s"] >= dead + RECOVERY_PAUSE
        and dead < ready < end
        and first is not None
        and ready <= first - offset < end
        and bool(outage)
        and fault["pubacks_observed_while_worker_down"] > 0
        and fault["outage_events_with_accept_receipts"] == len(outage)
        and fault["outage_events_matched_in_store"] == len(outage)
        and unchanged
        and fault["replay_transport"]["reason"] == 0
        and replayed.duplicates_observed >= 1
    )


async def rate_trial(
    arm: Arm,
    trial: Json,
    broker: str,
    devices: list[Device],
    users: dict[int, tuple[str, str]],
    db: DynamoDBClient,
    scratch: Path,
    output: Path,
) -> None:
    table = f"herbie-load-{arm.name}-{uuid4().hex[:10]}"
    clients = [LoadClient(device.client_id) for device in devices]
    workers: list[Worker] = []
    offers: dict[str, Offer] = {}
    samples: list[Json] = trial["samples"]
    failures: list[str] = trial["failures"]
    sampler: asyncio.Task[None] | None = None
    perturbation: asyncio.Task[None] | None = None
    start: float | None = None
    end: float | None = None
    offset = 0.0
    trial.update({"plan": asdict(arm), "table": table, "workers": [], "drain": {}})
    try:
        worker = start_worker(scratch, table, devices, restarted=False)
        workers.append(worker)
        trial["first_worker_ready_epoch"] = await worker_ready(worker)
        trial["initial_queues"] = await clean_queues()
        async with client_pool(clients):
            sampler = asyncio.create_task(sample(broker, clients, samples, queues=True))
            trial["generator_ramp"] = await connect_fleet(devices, clients, users)
            if not any(client.active for client in clients):
                raise RuntimeError("no publishers connected")
            start = time.monotonic() + 0.25
            end = start + arm.seconds
            offset = time.time() - time.monotonic()
            trial.update({"start_s": start, "end_s": end, "epoch_minus_monotonic_s": offset})
            if arm.name == "recovery":
                trial["fault"] = {}
                perturbation = asyncio.create_task(
                    disrupt_worker(
                        start,
                        start + arm.seconds / 2,
                        db,
                        table,
                        scratch,
                        devices,
                        clients,
                        offers,
                        workers,
                        trial["fault"],
                    )
                )
            elif arm.name == "with-hot":
                trial["acl_probe"] = {}
                perturbation = asyncio.create_task(
                    probe_tenant_acl(start + arm.seconds / 2, devices, users, trial["acl_probe"])
                )
            try:
                await pace(arm, devices, clients, start, offers)
            finally:
                trial["pace_finished_at_s"] = time.monotonic()
            await until(lambda: not any(client.pending for client in clients), PUBACK_DRAIN)
            if perturbation is not None:
                task, perturbation = perturbation, None
                await task
        closed_at = time.monotonic()
        trial["publishers_closed_at_s"] = closed_at
        trial["drain"] = await confirm_drain(samples, closed_at, arm.drain_seconds, workers[-1])
    except Exception as error:
        failures.append(f"workload interruption: {type(error).__name__}: {error}")
    finally:
        for background in (perturbation, sampler):
            if background is not None:
                try:
                    await cancel(background)
                except Exception as error:
                    failures.append(f"background task failed: {type(error).__name__}: {error}")
        for worker in workers:
            code = await asyncio.to_thread(stop_worker, worker)
            trial["workers"].append({"pid": worker.process.pid, "exit_code": code})
        trial["clients"] = list(client_rows(devices, clients))

    if not workers:
        return
    exit_codes = [entry["exit_code"] for entry in trial["workers"]]
    if exit_codes != ([sigkill_exit_code(), 0] if arm.name == "recovery" else [0]):
        failures.append(f"unexpected worker exits: {exit_codes}")
    final_queues = trial["drain"].get("final_gauges")
    if final_queues is None or any(final_queues[DEAD_LETTER_QUEUE][f] for f in QUEUE_FIELDS):
        failures.append("post-load queue drain or empty DLQ not confirmed")
    if any(client.connected_at is None or client.error is not None for client in clients):
        failures.append("not all publisher sessions connected and stayed healthy")

    # Correlating logs and scanning the store after the load avoids load-time read traffic.
    trial["receipts"] = collect_receipts(workers, offers, devices)
    store = reconcile_store(db, table, offers, arm.scan_seconds)
    trial["store"] = store
    if start is None or end is None:
        return
    require_sampling(samples, start, end, failures)
    trial["observed_offer_window_seconds"] = max(
        0, min(end, trial.get("pace_finished_at_s", start)) - start
    )
    drift = max(
        abs(time.time() - time.monotonic() - offset),
        max((abs(row["epoch_minus_monotonic_s"] - offset) for row in samples), default=0),
    )
    trial["wall_clock_drift_seconds"] = drift
    if drift > 0.1:
        failures.append("runner wall/monotonic clocks diverged by more than 100 ms")
    drain = trial["drain"]
    if drain.get("empty_confirmed"):
        drain["confirmed_seconds_after_offer_window"] = drain["confirmed_at_s"] - end
    trial["total"] = total = measure(offers.values(), start, offset, arm.seconds)
    trial["tenants"] = tenants = {
        str(tenant): measure(
            (offer for offer in offers.values() if offer.device.tenant == tenant),
            start,
            offset,
            arm.seconds,
        )
        for tenant in range(3)
    }
    for tenant, metrics in tenants.items():
        metrics["routed_worker_errors"] = trial["receipts"]["routed_worker_errors"][tenant]
    for metrics in (total, *tenants.values()):
        metrics["unmatched_offered_events"] = (
            metrics["offered"] - metrics["matched_durable_events"] if store["complete"] else None
        )

    target = sum(rate for _, rate in arm.streams)
    trial["offered_target_met"] = (
        total["scheduled"] == arm.seconds * target
        and total["writes_crossing_slot_deadline"] == 0
        and all(count == target for count in total["one_second_buckets_in_window"]["offered"])
        and all(
            all(
                count == rate
                for count in tenants[str(tenant)]["one_second_buckets_in_window"]["offered"]
            )
            for tenant, rate in arm.streams
            if tenant is not None
        )
        and trial.get("pace_finished_at_s", 0) >= end
    )
    if arm.name == "peak":
        full_seconds = (
            arm.seconds
            if trial["pace_finished_at_s"] >= end
            else int(trial["observed_offer_window_seconds"])
        )
        buckets = total["one_second_buckets_in_window"]
        trial["peak_readout"] = {
            "classification": (
                "target_offered" if trial["offered_target_met"] else "partial_offer_attempt"
            ),
            "target_offers_per_second": target,
            "one_second_buckets_at_target": sum(n == target for n in buckets["offered"]),
            "fully_observed_seconds": full_seconds,
            "rates_over_observed_full_seconds": {
                key: sum(buckets[key][:full_seconds]) / full_seconds if full_seconds else None
                for key in ("offered", "pubacked", "accepted")
            },
            "not_a_capacity_ceiling": True,
        }
    if not trial["offered_target_met"] or total["offered"] != total["success_pubacks"]:
        failures.append("scheduled offer or successful PUBACK target incomplete")
    if (
        not store["complete"]
        or store["duplicate_id_rows"]
        or store["unexpected_ids_or_partitions"]
        or store["event_rows"] != total["offered"]
        or store["matched_offered_events"] != total["offered"]
    ):
        failures.append("durable event keys/count do not reconcile to the complete offered set")
    receipts = trial["receipts"]
    if any(
        receipts[key] for key in ("malformed_receipts", "unexpected_receipts", "repeated_accepts")
    ):
        failures.append("worker receipt stream contains unmatched, malformed or repeated accepts")
    if arm.name == "recovery":
        if not analyze_recovery(trial.get("fault", {}), offers, end, offset):
            failures.append("mid-load outage, durable replay or recovery timing incomplete")
    elif total["accepted_receipts"] != total["offered"]:
        failures.append("worker acceptance receipts do not reconcile to the offered set")
    if arm.name == "with-hot" and not trial.get("acl_probe", {}).get("explicitly_denied"):
        failures.append("no explicit MQTT 5 authorization denial for the hot-to-control probe")
    for stats in (total, *tenants.values()):
        if stats["scheduled"] and any(
            not stats[key]["samples"] or stats[key]["negative_samples"] for key in LATENCY_FIELDS
        ):
            failures.append("missing or invalid per-lane latency samples")
            break

    path = output / f"{arm.name}-offers.jsonl"
    trial["raw_offers"] = path.name
    with path.open("w", encoding="utf-8") as file:
        for offer in offers.values():
            row = {
                "device": offer.device.index,
                "message_id": str(offer.message_id),
                "sequence": offer.sequence,
                "tick": offer.tick,
                **asdict(offer.tx),
                "accepted_epoch": offer.accepted_epoch,
                "accepted_worker": offer.accepted_worker,
                "worker_ingress_epoch_from_store": offer.received_epoch,
                "duplicate_deliveries_observed": offer.duplicates_observed,
            }
            file.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")


def archive(path: Path, report: Json) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def compare_control(before: Json, after: Json) -> Json:
    a = before["tenants"]["0"]
    b = after["tenants"]["0"]
    return {
        "comparable": not before["failures"] and not after["failures"],
        "tenant": 0,
        "with_hot_minus_control_only": {
            "latency_ms": {
                key: {
                    p: b[key][p] - a[key][p] if None not in (a[key][p], b[key][p]) else None
                    for p in ("p50_ms", "p95_ms", "p99_ms")
                }
                for key in LATENCY_FIELDS
            },
            "transport_errors": sum(b["transport_errors"].values())
            - sum(a["transport_errors"].values()),
            "routed_worker_errors": sum(b["routed_worker_errors"].values())
            - sum(a["routed_worker_errors"].values()),
            "matched_durable_events": b["matched_durable_events"] - a["matched_durable_events"],
            "accepted_receipts_per_second_in_window": b["observed_per_second_in_window"]["accepted"]
            - a["observed_per_second_in_window"]["accepted"],
        },
    }


def test_hosted_mqtt_load_evidence(tmp_path: Path) -> None:
    profile = os.environ.get("HERBIE_MQTT_LOAD_PROFILE", "smoke")
    output = Path(os.environ.get("HERBIE_MQTT_LOAD_EVIDENCE_DIR", str(tmp_path / "evidence")))
    output.mkdir(parents=True, exist_ok=True)
    summary = output / "summary.json"
    failures: list[str] = []
    trials: list[Json] = []
    report: Json = {
        "schema_version": 1,
        "profile": profile,
        "status": "incomplete",
        "seed": SEED,
        "started_utc": datetime.now(UTC).isoformat(),
        "trials": trials,
        "failures": failures,
        "runner": {
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
            **{
                key: os.environ.get(key)
                for key in (
                    "GITHUB_REPOSITORY",
                    "GITHUB_RUN_ID",
                    "GITHUB_RUN_ATTEMPT",
                    "GITHUB_REF",
                    "GITHUB_EVENT_NAME",
                    "RUNNER_ENVIRONMENT",
                    "RUNNER_ARCH",
                    "ImageOS",
                    "ImageVersion",
                )
            },
        },
    }
    archive(summary, report)
    users: dict[int, tuple[str, str]] = {}
    db: DynamoDBClient | None = None
    try:
        assert profile == "connections" or profile in ARMS, f"unknown load profile: {profile}"
        assert sys.platform == "linux", "the experiment requires Linux Docker and /proc metrics"
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        assert os.environ.get("GITHUB_SHA", commit) == commit, "runner checked out the wrong SHA"
        report["commit"] = commit
        services = containers()
        report["containers"] = services
        broker: str = services["rabbitmq"]["id"]
        db = boto3.client(
            "dynamodb",
            endpoint_url=DYNAMODB,
            region_name=REGION,
            aws_access_key_id=AWS_LOCAL["AWS_ACCESS_KEY_ID"],
            aws_secret_access_key=AWS_LOCAL["AWS_SECRET_ACCESS_KEY"],
            config=Config(
                proxies={}, connect_timeout=3, read_timeout=10, retries={"total_max_attempts": 1}
            ),
        )
        wait_for_services(db)
        devices = fleet(profile, 2000 if profile == "connections" else PUBLISHER_COUNT)
        report["fleet"] = [
            {
                "device": d.index,
                "tenant": d.tenant,
                "tenant_id": str(d.tenant_id),
                "charger_id": str(d.charger_id),
                "boot_id": str(d.boot_id),
            }
            for d in devices
        ]
        report["logical_devices_by_tenant"] = dict(Counter(str(d.tenant_id) for d in devices))
        report["authorization_scope"] = (
            "shared connect-only synthetic principal"
            if profile == "connections"
            else "one synthetic principal per tenant with an exact device-route allowlist"
        )
        for tenant in (-1,) if profile == "connections" else range(3):
            username = f"herbie-load-{uuid4().hex[:12]}"
            password = secrets.token_hex(16)
            users[tenant] = (username, password)
            provision(username, password, (d.topic for d in devices if d.tenant == tenant))

        if profile == "connections":
            trial: Json = {"name": profile, "samples": [], "failures": []}
            trials.append(trial)
            archive(summary, report)
            asyncio.run(connections(broker, devices, users, trial))
        else:
            for arm in ARMS[profile]:
                trial = {"name": arm.name, "samples": [], "failures": []}
                trials.append(trial)
                archive(summary, report)
                asyncio.run(rate_trial(arm, trial, broker, devices, users, db, tmp_path, output))
                final_queues = trial["drain"].get("final_gauges")
                if final_queues is None or any(
                    final_queues[DEAD_LETTER_QUEUE][f] for f in QUEUE_FIELDS
                ):
                    break  # Do not start a paired arm against a contaminated broker.
            if len(trials) != len(ARMS[profile]):
                failures.append("paired arm not started: previous arm did not leave clean queues")
            elif profile == "hot-tenant":
                before, after = trials
                if "tenants" in before and "tenants" in after:
                    report["control_comparison"] = compare_control(before, after)
    except Exception as error:
        failures.append(f"{type(error).__name__}: {error}")
    finally:
        if db is not None:
            db.close()
        for username, _ in users.values():
            try:
                rabbit(f"/users/{username}", "DELETE")
            except Exception as error:
                failures.append(f"fixture user cleanup failed: {type(error).__name__}: {error}")
        failures.extend(
            f"{trial['name']}: {error}" for trial in trials for error in trial["failures"]
        )
        report["finished_utc"] = datetime.now(UTC).isoformat()
        report["status"] = "incomplete" if failures else "complete"
        archive(summary, report)
    print(f"MQTT load evidence: {summary}")
    assert not failures, "\n".join(failures)
