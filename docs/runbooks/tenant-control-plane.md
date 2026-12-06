# Tenant Control Plane

Start the existing PostgreSQL service with `docker compose up -d --wait postgres`.
Provision only in a disposable local database using the bootstrap role. Set
the following URLs in an operator shell, not in the API's environment:

| Variable | Login | Use |
|---|---|---|
| `HERBIE_BOOTSTRAP_DATABASE_URL` | `POSTGRES_USER` | One-time role provisioning |
| `HERBIE_MIGRATION_DATABASE_URL` | `herbie_migrator` | DDL and migration history |
| `HERBIE_DATABASE_URL` | `herbie_api` | API transactions |

Use standard `postgresql://` URLs pointing at the same database and endpoint
for provisioning. Give each login a distinct password supplied out of band.
Run `uv run herbie-db-migrate --provision` once to create the logins and migrate.
For upgrades, set only the migration URL and run `uv run herbie-db-migrate`.
Never supply the bootstrap or migration URL to the API. When serving from the
Compose container, set its serving URL host to `postgres`, not `localhost`.

Provision principals and active memberships before operator use. The service
requires `HERBIE_OIDC_ISSUER`, `HERBIE_OIDC_AUDIENCE`, and the RSA PEM public key
in `HERBIE_OIDC_PUBLIC_KEY`. Only the issuer keeps a signing key. The synthetic
CI fixture generates an ephemeral key and exercises signature and claims
validation, not a live identity provider.

The routes below require `Authorization: Bearer <access-token>` and the
`/api/v1/tenants/{tenant_id}` prefix. `GET` returns `items` and `next_cursor`;
pass `next_cursor` back as `cursor` on the same route and tenant. On the latest
list endpoint the limit and cursor are based on chargers, not reading count.

| Route | Read | Admin write |
|---|---|---|
| `/sites` | List site policy | `POST` saves site configuration keyed by `id` |
| `/chargers` | List chargers and connectors | `POST` saves charger configuration and upserts the supplied connectors |
| `/tariffs` | List current tariff versions | `POST` appends a server-numbered version |
| `/chargers/latest` | List authorized per-connector latest readings | None |
| `/chargers/{charger_id}/latest` | Read one charger from the authorized fleet | None |

A missing or invalid token returns `401` on a configured API. Unknown and
unauthorized tenants both return `404`. A viewer cannot write (`403`). A
cross-scope cursor returns `400`. Extra body fields, including `tenant_id`, are
rejected. A conflicting foreign key or tariff version returns `409`; retry
conflicting tariff appends after re-reading the current version. Normal admin
writes create an audit record. There is no API for deleting fleet data, reading
the principal directory, or using arbitrary SQL as the serving login.

## Sessions And Power

An administrator starts a session with `POST /sessions` and
`{charger_id, connector_id, weight}`. End it with `POST /sessions/{id}/stop`.
Both require `Idempotency-Key`. Reuse that key only to retry the same action.
Read `/sessions` for transition state and `/allocations` for the distinct
target and applied power limits. A stopped connector is not reusable while an
unacknowledged command or a nonzero applied limit remains.

The device subscribes to its exact `herbie/v1/tenants/{tenant}/chargers/{charger}/down/commands`
topic and publishes on its exact `.../up/control/ack` topic at QoS 1. Grant no
other device topic rights. Apply only unexpired commands at a newer version;
deduplicate retries by stable command ID and version. The ACK body carries
`command_id`, `connector_id`, `version`, and `applied_w`. If an ACK expires,
investigate device state before recovering the held capacity.

## Metering And Billing

Set the telemetry worker's serving database URL to meter accepted readings.
Choose `tariff_id` in the start request to freeze its current tenant tariff.
Unpriced sessions authorize charging but cannot be billed. The first cumulative
reading is a baseline, not consumption. Send later readings before stopping;
wait for the expected meter result before finalizing a charge. The charge is
immutable and late readings do not revise it.

An administrator finalizes a stopped, priced session with
`POST /billing/charges/{session_id}`. Read charges and reconciled lifecycle
counts at `/billing/charges` and `/billing/usage`. Use `POST /billing/invoices`
with aware `period_start` and `period_end` for a closed, nonoverlapping period.
Retrying that period returns the original platform invoice. The demo platform
fee is USD 0.05 per completed session, not the operator's tariff or revenue.
