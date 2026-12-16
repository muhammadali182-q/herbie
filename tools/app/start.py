import json
import os
import secrets
import socket
import subprocess
import sys
import time
import webbrowser
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.request import Request, urlopen
from uuid import uuid4

TOOLS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TOOLS / "autoscaler"), str(TOOLS / "mapreduce")]

import job
import run

ISSUER, AUDIENCE, SUBJECT = "https://herbie-local.invalid", "herbie-local", "local-admin"
PROJECT = [
    "-p", "herbie-full", "-f", "compose.yaml",
    "-f", "tools/autoscaler/memory.yaml", "-f", "tools/app/ports.yaml",
]


def free_port(*choices):
    for port in choices:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return port
            except OSError:
                pass
    raise SystemExit(f"none of these ports are free: {choices}")


def make_fleet():
    fleet = []
    for _ in range(3):
        sites = [str(uuid4()), str(uuid4())]
        chargers = [{"id": str(uuid4()), "site": sites[n // 2]} for n in range(3)]
        fleet.append({"id": str(uuid4()), "sites": sites, "chargers": chargers})
    return fleet


def database(fleet, env):
    import psycopg
    from herbie.tenancy.migrate import MIGRATION_ROLE, SERVING_ROLE

    address = f"127.0.0.1:{env['HERBIE_PG_PORT']}/herbie"
    admin = f"postgresql://herbie:local_only@{address}"
    for attempt in range(30):
        try:
            psycopg.connect(admin).close()
            break
        except psycopg.OperationalError:
            if attempt == 29:
                raise
            time.sleep(1)
    migrator, server = secrets.token_hex(16), secrets.token_hex(16)
    subprocess.run(
        [sys.executable, "-m", "herbie.tenancy.migrate", "--provision"],
        check=True,
        env=os.environ | {
            "HERBIE_BOOTSTRAP_DATABASE_URL": admin,
            "HERBIE_MIGRATION_DATABASE_URL": f"postgresql://{MIGRATION_ROLE}:{migrator}@{address}",
            "HERBIE_DATABASE_URL": f"postgresql://{SERVING_ROLE}:{server}@{address}",
        },
    )
    env["HERBIE_DATABASE_URL"] = f"postgresql://{SERVING_ROLE}:{server}@postgres:5432/herbie"
    principal = uuid4()
    with psycopg.connect(admin) as db:
        db.execute(
            "INSERT INTO control.principals (principal_id, issuer, subject) VALUES (%s, %s, %s)",
            (principal, ISSUER, SUBJECT),
        )
        for number, tenant in enumerate(fleet, 1):
            db.execute(
                "INSERT INTO control.tenants (tenant_id, name) VALUES (%s, %s)",
                (tenant["id"], f"Operator {number}"),
            )
            db.execute(
                "INSERT INTO control.memberships (tenant_id, principal_id, access_role, active) "
                "VALUES (%s, %s, 'admin', true)",
                (tenant["id"], principal),
            )


def keys():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, public.decode()


def make_token(private):
    import jwt

    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": SUBJECT, "iat": now - 60, "exp": now + 43200}
    return jwt.encode(claims, private, algorithm="RS256")


def api(token, tenant, path, body=None, key=None):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    request = Request(
        f"http://127.0.0.1:{os.environ['HERBIE_API_HOST_PORT']}/api/v1/tenants/{tenant}{path}",
        None if body is None else json.dumps(body).encode(),
        headers,
        method="POST",
    )
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def register(token, fleet):
    for tenant in fleet:
        for name, site in zip(("North depot", "South depot"), tenant["sites"], strict=True):
            api(token, tenant["id"], "/sites", {"id": site, "name": name, "power_limit_w": 10000})
        for number, charger in enumerate(tenant["chargers"], 1):
            api(token, tenant["id"], "/chargers", {
                "id": charger["id"], "site_id": charger["site"], "name": f"Charger {number}",
                "power_limit_w": 7200, "connectors": [{"id": 1, "power_limit_w": 7200}],
            })
        tenant["tariff"] = str(uuid4())
        api(token, tenant["id"], "/tariffs", {
            "id": tenant["tariff"], "name": "Standard", "currency": "EUR",
            "energy_minor_per_kwh": 37, "session_fee_minor": 25,
        })


class Chargers:
    def __init__(self, fleet):
        from paho.mqtt import client as mqtt

        self.fleet, self.watts, self.energy, self.sequence = fleet, {}, {}, 0
        self.boot, self.started = str(uuid4()), datetime.now(UTC).isoformat()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.username_pw_set("herbie", "local_only")
        self.client.on_connect = lambda c, *_: c.subscribe(
            "herbie/v1/tenants/+/chargers/+/down/commands", qos=1
        )
        self.client.on_message = self.command
        self.client.connect("127.0.0.1", 1883)
        self.client.loop_start()

    def command(self, client, _, message):
        command = json.loads(message.payload)
        self.watts[command["charger_id"]] = command["target_w"]
        ack = {
            "command_id": command["id"], "connector_id": command["connector_id"],
            "version": command["version"], "applied_w": command["target_w"],
        }
        client.publish(message.topic.replace("down/commands", "up/control/ack"), json.dumps(ack), 1)

    def report(self, seconds):
        self.sequence += 1
        for number, tenant in enumerate(self.fleet):
            for position, charger in enumerate(tenant["chargers"]):
                watts = self.watts.get(charger["id"], 0)
                status = "charging" if watts else "available"
                if number == 2 and position == 2 and time.time() % 60 < 10:
                    status = "faulted"
                total = self.energy.get(charger["id"], 1000) + watts * seconds / 3600
                self.energy[charger["id"]] = total
                now = datetime.now(UTC).isoformat()
                topic = f"herbie/v1/tenants/{tenant['id']}/chargers/{charger['id']}/up/telemetry"
                self.client.publish(topic, json.dumps({
                    "schema_version": "1.0", "message_id": str(uuid4()),
                    "message_type": "telemetry.reported", "occurred_at": now, "sent_at": now,
                    "boot_id": self.boot, "boot_started_at": self.started,
                    "sequence": self.sequence, "tenant_id": tenant["id"],
                    "charger_id": charger["id"], "connector_id": 1,
                    "payload": {
                        "cumulative_energy_wh": int(total), "power_w": watts, "status": status,
                    },
                }), qos=1)


def start_sessions(token, fleet):
    for tenant in fleet:
        tenant["sessions"] = [
            api(token, tenant["id"], "/sessions", {
                "charger_id": charger["id"], "connector_id": 1, "weight": 1,
                "tariff_id": tenant["tariff"],
            }, key=str(uuid4()))
            for charger in tenant["chargers"][:2]
        ]


def stop_sessions(token, fleet):
    for tenant in fleet:
        session = tenant["sessions"][1]
        tenant["stopped"] = api(
            token, tenant["id"], f"/sessions/{session['id']}/stop", key=str(uuid4())
        )


def bill(token, fleet):
    for tenant in fleet:
        session = tenant["stopped"]
        api(token, tenant["id"], f"/billing/charges/{session['id']}", {})
        end = datetime.fromisoformat(session["stopped_at"]) + timedelta(microseconds=1)
        api(token, tenant["id"], "/billing/invoices", {
            "period_start": session["started_at"], "period_end": end.isoformat(),
        })


def totals(folder):
    store = SimpleNamespace(
        endpoint="http://127.0.0.1:9000", bucket="herbie-raw-local",
        user="herbie", password="local_only_change_me",
    )
    job.fetch(folder, store)
    result = job.run(folder, 2)
    if result["files"]:
        Path("mapreduce-result.json").write_text(json.dumps(result, indent=2))


def wait_for_worker():
    for _ in range(60):
        try:
            if run.queue_stats()[2]:
                return
        except OSError:
            pass
        time.sleep(2)
    raise SystemExit("worker did not start; check docker compose -p herbie-full logs worker")


def main():
    fleet, env = make_fleet(), os.environ
    private, public = keys()
    env.update(
        HERBIE_OIDC_ISSUER=ISSUER, HERBIE_OIDC_AUDIENCE=AUDIENCE, HERBIE_OIDC_PUBLIC_KEY=public,
        HERBIE_ARCHIVE_FLUSH_INTERVAL_SECONDS="5",
        HERBIE_REGISTERED_DEVICES=json.dumps(
            [f"{t['id']}/{c['id']}" for t in fleet for c in t["chargers"]]
        ),
    )
    subprocess.run(
        "docker compose -f compose.yaml --profile app --profile control stop".split(),
        check=True,
    )
    run.FILES[:] = [*PROJECT, "--profile", "control"]
    dashboard = chargers = None
    try:
        run.compose("down", "-v")
        env["HERBIE_PG_PORT"] = str(free_port(5432, 5433, 15433, 25432, 35432))
        env["HERBIE_API_HOST_PORT"] = str(free_port(8080, 8081, 18080, 28080))
        run.compose("up", "-d", "--wait", "postgres", "rabbitmq")
        run.compose("up", "-d", "dynamodb", "minio")
        database(fleet, env)
        run.compose(
            "up", "-d", "--build", "--wait",
            "api", "web", "worker", "control-worker", "archive-worker",
        )
        wait_for_worker()
        token = make_token(private)
        register(token, fleet)
        chargers = Chargers(fleet)
        dashboard = subprocess.Popen(
            [sys.executable, str(TOOLS / "dashboard" / "serve.py"), "--no-open"]
        )
        print("\nOpen http://127.0.0.1:5173 and paste one tenant ID and the token.\n")
        for number, tenant in enumerate(fleet, 1):
            print(f"Operator {number} tenant ID: {tenant['id']}")
        print(f"\nToken:\n{token}\n")
        if sys.platform == "win32":
            subprocess.run("clip", input=token, text=True, check=False)
            print("The token is also copied to your clipboard.")
        print("Keep this window open. Press Ctrl+C to shut everything down.", flush=True)
        webbrowser.open("http://127.0.0.1:5173")
        folder = Path("demo-archive", f"app-{datetime.now():%H%M%S}")
        steps = [(10, start_sessions), (100, stop_sessions), (115, bill)]
        begin, tick = time.monotonic(), 0
        while True:
            chargers.report(2)
            tick += 1
            if steps and time.monotonic() - begin >= steps[0][0]:
                step = steps.pop(0)[1]
                try:
                    step(token, fleet)
                    print(f"done: {step.__name__.replace('_', ' ')}", flush=True)
                except (OSError, KeyError) as error:
                    print(f"{step.__name__} failed: {error}", flush=True)
            if tick % 10 == 0:
                try:
                    totals(folder)
                except Exception as error:
                    print(f"MapReduce skipped: {error}", flush=True)
            time.sleep(2)
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        if dashboard:
            dashboard.terminate()
        if chargers:
            chargers.client.loop_stop()
        run.compose("down", "-v")


if __name__ == "__main__":
    main()
