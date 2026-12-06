# Clean Stack Demo

Run from the repository root on a machine with uv, Python 3.12+, and the local
Docker Engine using the default context and current Compose plugin:

```sh
uv run python tools/demo/run.py
```

No cloud account or saved `.env` is needed. The script requires loopback ports
1883, 5173, 5432, 5672, 8001, 8080, 9000, 9001, 15672, and 15692 to be free.
It uses a new Compose project, generates disposable credentials and a local
RS256 signing key, and tears down only the resources it created. Do not run
it against a shared Docker daemon or with real credentials.

1. Start PostgreSQL, RabbitMQ, DynamoDB Local, and MinIO. Provision separate
   DB logins, apply migrations, and seed the tenant and operator membership.
2. Start API, operator dashboard, and workers. Register one site, charger,
   connector, and tariff. Provision exact MQTT permissions for the device.
3. Publish synthetic telemetry. Reconcile the event separately in DynamoDB and
   in a canonical MinIO archive, then read it through the dashboard proxy.
4. Start a priced session, receive and acknowledge an MQTT power limit, meter
   cumulative readings, and stop the session. Confirm zero-power release.
5. Finalize the charge and closed-period platform invoice. Repeat invoice
   generation and compare the stored response. Tear down the Compose project.

The `Clean Stack Demo` Actions workflow uploads `herbie-clean-stack-demo` with
the runner's JSON report. In a manual run it writes
`artifacts/raw/clean-stack-demo.json`. The proxy check serves real dashboard
assets but does not execute React in a browser. UI behavior has separate
component tests. This demo does not exercise a live IdP or AWS.

See the [hosted demo baseline](../evidence/clean-stack-demo-baseline.md) for the
measured fixture, commit, and run.
