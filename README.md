# H.E.R.B.I.E.

H.E.R.B.I.E. is a multi-tenant EV charging management platform being developed
for the SE 315 Cloud Computing project. It explores how multiple charging
operators can share a cloud platform while retaining isolated data,
tenant-specific configuration, safe site power allocation, usage metering, and
billing.

The project is currently under implementation. Scalability, availability, and
cost figures are targets or models until they are linked to measured evidence.

## Project Scope

- Track B: Solutions on Cloud
- Three simulated charging operators
- Simplified, versioned MQTT charger protocol
- Operator and driver web console over the tenant-scoped API
- Per-tenant sites, chargers, tariffs, maintenance windows, power limits, and rate limits
- Session authorization, metering, allocation, fault alerts, and configurable billing
- Reproducible deployment, readiness monitoring, upgrade, and teardown procedures

Real charger hardware, payment processing, and full OCPP conformance are
outside the semester prototype. See [the project scope](docs/product/scope.md)
for the complete boundary.

## Documentation

- [Documentation index](docs/README.md)
- [Requirements and acceptance criteria](docs/product/requirements.md)
- [Requirements traceability](docs/product/traceability.md)
- [Architecture overview](docs/architecture/overview.md)
- [Semester implementation plan](docs/roadmap/semester-plan.md)
- [Engineering journal](docs/ENGINEERING_JOURNAL.md)
- [Assignment 1 assumption review](docs/deliverables/d1-assumption-review.md)
- [Architecture decision records](docs/adr/README.md)
- [Clean-stack demonstration](docs/delivery/demo.md)
- [Delivery report and evidence index](docs/delivery/report.md)

## Status

The integrated candidate has a [hosted clean-stack result](docs/evidence/clean-stack-demo-baseline.md).
See [traceability](docs/product/traceability.md) for the distinction between
what passed, what remains partial, and what is blocked from cloud deployment.

## Development

The backend requires Python 3.12 or later and
[uv](https://docs.astral.sh/uv/). Run the fast checks with:

```powershell
uv sync --all-groups
uv run pytest
```

PostgreSQL, RabbitMQ/MQTT, DynamoDB Local, and MinIO are defined in
`compose.yaml`. See the [local development runbook](docs/runbooks/local-development.md)
for setup, service endpoints, validation, and reset instructions.

On a Docker-enabled machine with the default local Docker context, run the
isolated demonstration from this checkout:

```sh
uv run python tools/demo/run.py
```

## License

This project is available under the [MIT License](LICENSE).
