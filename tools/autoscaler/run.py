import argparse
import base64
import csv
import json
import math
import os
import subprocess
import threading
import time
from datetime import UTC, datetime
from urllib.request import Request, urlopen
from uuid import NAMESPACE_URL, uuid4, uuid5

QUEUE = "herbie.telemetry.v1"
FILES = ["-f", "compose.yaml"]
DEVICES = [
    (str(uuid5(NAMESPACE_URL, f"tenant{i % 3}")), str(uuid5(NAMESPACE_URL, f"charger{i}")))
    for i in range(300)
]


def profile(t, a):
    if a.flat:
        return a.flat
    hour = t % a.day / a.day * 24
    ramp = max(0, min(1, hour - 16, 22 - hour))
    return a.base + (a.peak - a.base) * ramp


def decide(a, arrival, backlog, history, t):
    if a.policy == "fixed":
        return a.workers
    if a.policy == "predictive":
        ahead = (t + a.horizon) % a.day
        near = [r for s, r in history if abs(s % a.day - ahead) <= a.interval]
        arrival = max([arrival, *near])
    need = math.ceil((arrival + backlog / a.drain) / a.capacity)
    return max(a.min, min(a.max, need))


def estimate(samples):
    (start, first, queued), (end, last, waiting) = samples[0], samples[-1]
    if end == start:
        return 0, 0
    done = max(0, last - first)
    arrival = max(0, done + waiting - queued) / (end - start)
    return round(arrival, 1), round(done / (end - start), 1)


def queue_stats():
    request = Request(f"http://127.0.0.1:15672/api/queues/%2F/{QUEUE}")
    token = base64.b64encode(b"herbie:local_only").decode()
    request.add_header("Authorization", f"Basic {token}")
    with urlopen(request, timeout=5) as response:
        data = json.load(response)
    stats = data.get("message_stats", {})
    return stats.get("ack", 0), data.get("messages", 0), data.get("consumers", 0)


def compose(*args, check=True):
    subprocess.run(["docker", "compose", *FILES, "--profile", "app", *args], check=check)


def scale(n):
    compose("up", "-d", "--no-recreate", "--no-deps", "--scale", f"worker={n}", "worker")


def publish(a, stop, sent):
    from paho.mqtt import client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set("herbie", "local_only")
    client.max_inflight_messages_set(1000)
    client.connect("127.0.0.1", 1883)
    client.loop_start()
    boot, started = str(uuid4()), datetime.now(UTC).isoformat()
    begin = last = time.monotonic()
    owed = 0
    while not stop.is_set():
        now = time.monotonic()
        owed += profile(now - begin, a) * (now - last)
        last = now
        while owed >= 1:
            tenant, charger = DEVICES[sent[0] % len(DEVICES)]
            seen = datetime.now(UTC).isoformat()
            event = {
                "schema_version": "1.0",
                "message_id": str(uuid4()),
                "message_type": "telemetry.reported",
                "occurred_at": seen,
                "sent_at": seen,
                "boot_id": boot,
                "boot_started_at": started,
                "sequence": sent[0],
                "tenant_id": tenant,
                "charger_id": charger,
                "connector_id": 1,
                "payload": {
                    "cumulative_energy_wh": sent[0] // len(DEVICES) * 20,
                    "power_w": 7200,
                    "status": "charging",
                },
            }
            topic = f"herbie/v1/tenants/{tenant}/chargers/{charger}/up/telemetry"
            client.publish(topic, json.dumps(event), qos=1)
            sent[0] += 1
            owed -= 1
        time.sleep(0.05)
    client.disconnect()
    client.loop_stop()


def summarise(rows, a):
    measured = [r for r in rows if r["t"] >= a.seconds - a.window]
    gaps = [b["t"] - r["t"] for r, b in zip(measured, measured[1:])] + [a.interval]
    delays, pending = [], None
    for r in measured:
        if pending and r["consumers"] >= pending[1]:
            delays.append(r["t"] - pending[0])
            pending = None
        if r["target"] > r["consumers"] and not pending:
            pending = (r["t"], r["target"])
    span = measured[-1]["t"] - measured[0]["t"]
    done = measured[-1]["acked"] - measured[0]["acked"]
    return {
        "policy": a.policy,
        "cpus": a.cpus,
        "max_backlog": max(r["backlog"] for r in measured),
        "mean_backlog": round(sum(r["backlog"] * g for r, g in zip(measured, gaps)) / sum(gaps)),
        "seconds_over_limit": round(
            sum(g for r, g in zip(measured, gaps) if r["backlog"] > a.limit)
        ),
        "worker_seconds": round(sum(r["consumers"] * g for r, g in zip(measured, gaps))),
        "mean_processed_per_second": round(done / span, 1) if span else 0,
        "mean_scale_out_seconds": round(sum(delays) / len(delays), 1) if delays else None,
    }


def parse(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("policy", choices=["fixed", "reactive", "predictive"])
    for name, default in [
        ("workers", 4), ("min", 1), ("max", 4), ("capacity", 15), ("base", 10),
        ("peak", 50), ("flat", 0), ("day", 360), ("days", 2), ("seconds", 0),
        ("horizon", 30), ("interval", 5), ("drain", 30), ("cooldown", 6), ("limit", 500),
    ]:
        p.add_argument(f"--{name}", type=int, default=default)
    p.add_argument("--cpus", type=float, default=0.2)
    a = p.parse_args(argv)
    a.window = a.seconds or a.day
    a.seconds = a.seconds or a.day * a.days
    return a


def main():
    a = parse()
    os.environ["HERBIE_DATABASE_URL"] = ""
    os.environ["HERBIE_REGISTERED_DEVICES"] = json.dumps([f"{t}/{c}" for t, c in DEVICES])
    os.environ["HERBIE_WORKER_CPUS"] = str(a.cpus)
    FILES.extend(["-f", "tools/autoscaler/memory.yaml", "-f", "tools/autoscaler/limits.yaml"])
    workers = a.workers if a.policy == "fixed" else a.min
    compose("stop", "worker", "archive-worker")
    compose("up", "-d", "--wait", "rabbitmq")
    compose("exec", "rabbitmq", "rabbitmqctl", "purge_queue", QUEUE, check=False)
    compose("up", "-d", "--build", "--force-recreate", "--scale", f"worker={workers}", "worker")
    deadline = time.monotonic() + 120
    while True:
        try:
            _, backlog, consumers = queue_stats()
            if consumers == workers and not backlog:
                break
        except OSError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit("workers did not start; check docker compose logs worker")
        time.sleep(2)
    stop, sent, rows, samples, history, low = threading.Event(), [0], [], [], [], 0
    sender = threading.Thread(target=publish, args=(a, stop, sent), daemon=True)
    sender.start()
    begin = time.monotonic()
    output_dir = os.path.join("artifacts", "autoscaler")
    os.makedirs(output_dir, exist_ok=True)
    name = os.path.join(output_dir, f"autoscaler-{a.policy}-{datetime.now():%H%M%S}.csv")
    log = open(name, "w", newline="")
    writer = None
    try:
        while (t := time.monotonic() - begin) < a.seconds:
            if not sender.is_alive():
                raise SystemExit("load generator stopped")
            acked, backlog, consumers = queue_stats()
            samples = [*samples, (t, acked, backlog)][-4:]
            arrival, processed = estimate(samples)
            target = decide(a, arrival, backlog, history, t)
            history.append((t, arrival))
            low = low + 1 if target < workers else 0
            if target > workers or low >= a.cooldown:
                scale(target)
                workers, low = target, 0
            row = dict(
                t=round(t), arrival=arrival, processed=processed, backlog=backlog,
                consumers=consumers, target=workers,
            )
            print(row, flush=True)
            rows.append(row | {"acked": acked})
            writer = writer or csv.DictWriter(log, rows[0])
            if len(rows) == 1:
                writer.writeheader()
            writer.writerow(rows[-1])
            log.flush()
            time.sleep(max(0, a.interval - (time.monotonic() - begin - t)))
    finally:
        stop.set()
        sender.join(5)
        log.close()
    print(json.dumps(summarise(rows, a) | {"sent": sent[0], "csv": name}, indent=2))


if __name__ == "__main__":
    main()
