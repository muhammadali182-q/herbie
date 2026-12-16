import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "autoscaler"))

import job
import run

FIELDS = ("samples", "energy_wh", "charging", "faults")


def generate():
    began = datetime.now(UTC) - timedelta(minutes=5)
    devices, readings, expected = [], [], {}
    for _ in range(3):
        tenant = str(uuid4())
        totals = expected[tenant] = dict.fromkeys(FIELDS, 0)
        for number in range(10):
            charger, boot, energy, previous = str(uuid4()), str(uuid4()), 0, None
            devices.append(f"{tenant}/{charger}")
            for i in range(20):
                status = "charging"
                if number in (7, 8) and i >= 10:
                    status = "available"
                if number == 9 and 8 <= i < 12:
                    status = "faulted"
                step = 100 if i and status == "charging" else 0
                energy += step
                totals["samples"] += 1
                totals["energy_wh"] += step
                totals["charging"] += status == "charging"
                totals["faults"] += status == "faulted" and previous != "faulted"
                previous = status
                at = (began + timedelta(seconds=i)).isoformat()
                readings.append({
                    "schema_version": "1.0", "message_id": str(uuid4()),
                    "message_type": "telemetry.reported", "occurred_at": at, "sent_at": at,
                    "boot_id": boot, "boot_started_at": began.isoformat(), "sequence": i,
                    "tenant_id": tenant, "charger_id": charger, "connector_id": 1,
                    "payload": {
                        "cumulative_energy_wh": energy,
                        "power_w": 7200 if status == "charging" else 0,
                        "status": status,
                    },
                })
    return devices, readings, expected


def publish(readings):
    from paho.mqtt import client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set("herbie", "local_only")
    client.connect("127.0.0.1", 1883)
    client.loop_start()
    sent = []
    for e in readings:
        topic = f"herbie/v1/tenants/{e['tenant_id']}/chargers/{e['charger_id']}/up/telemetry"
        sent.append(client.publish(topic, json.dumps(e), qos=1))
    for message in sent:
        message.wait_for_publish(30)
    client.disconnect()
    client.loop_stop()


def download(folder, tenants):
    import boto3

    s3 = boto3.client(
        "s3", endpoint_url="http://127.0.0.1:9000", region_name="us-east-1",
        aws_access_key_id="herbie", aws_secret_access_key="local_only_change_me",
    )
    for tenant in tenants:
        pages = s3.get_paginator("list_objects_v2").paginate(
            Bucket="herbie-raw-local", Prefix=f"raw/tenant_id={tenant}/"
        )
        for page in pages:
            for item in page.get("Contents", []):
                target = Path(folder, item["Key"])
                target.parent.mkdir(parents=True, exist_ok=True)
                s3.download_file("herbie-raw-local", item["Key"], str(target))


def total(rows, tenant):
    return {f: sum(r[f] for r in rows if r["tenant"] == tenant) for f in FIELDS}


def main():
    devices, readings, expected = generate()
    os.environ["HERBIE_DATABASE_URL"] = ""
    os.environ["HERBIE_REGISTERED_DEVICES"] = json.dumps(devices)
    run.FILES.extend(["-f", "tools/autoscaler/memory.yaml"])
    run.compose("stop", "worker", "archive-worker")
    run.compose("up", "-d", "--wait", "rabbitmq")
    run.compose("exec", "rabbitmq", "rabbitmqctl", "purge_queue", run.QUEUE, check=False)
    run.compose("up", "-d", "minio")
    run.compose(
        "up", "-d", "--build", "--force-recreate", "--scale", "worker=1",
        "dynamodb", "worker", "archive-worker",
    )
    deadline = time.monotonic() + 120
    while True:
        try:
            if run.queue_stats()[2] == 1:
                break
        except OSError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit("worker did not start; check docker compose logs worker")
        time.sleep(2)
    publish(readings)
    print(f"Sent {len(readings)} readings. Waiting for the archive...", flush=True)
    folder = Path("demo-archive", f"{datetime.now():%H%M%S}")
    deadline = time.monotonic() + 180
    while True:
        time.sleep(5)
        download(folder, expected)
        result = job.run(folder, 2)
        rows = result["chargers"]
        found = sum(r["samples"] for r in rows)
        print(f"Archived {found} of {len(readings)}", flush=True)
        if found >= len(readings) or time.monotonic() > deadline:
            break
    print(f"\n{'tenant':8} {'':10} " + " ".join(f"{f:>9}" for f in FIELDS))
    matched = True
    for tenant, want in expected.items():
        got = total(rows, tenant)
        matched = matched and got == want
        for label, values in (("sent", want), ("mapreduce", got)):
            print(f"{tenant[:8]} {label:10} " + " ".join(f"{values[f]:9}" for f in FIELDS))
    print("\nRESULT:", "MATCH" if matched else "MISMATCH")
    Path("mapreduce-result.json").write_text(json.dumps(result | {"match": matched}, indent=2))


if __name__ == "__main__":
    main()
