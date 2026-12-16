# H.E.R.B.I.E. on AWS

Operator-reviewed Terraform root for [ADR-0009](../../docs/adr/0009-aws-demo-infrastructure.md).
Use synthetic data only. Local development still uses `compose.yaml`. This
root has not been applied or verified against AWS.

| | `demo` | `prod-like` |
|---|---|---|
| RDS PostgreSQL 15 | Single-AZ, 20 GiB encrypted gp3, 1 day of automated backup retention | Multi-AZ DB **instance**, 20 GiB encrypted gp3, 7 days, deletion protection and final snapshot |
| ECS Fargate when enabled | One task per process | Two API and two telemetry tasks with AZ rebalancing across two private subnets; one archive and one control task |
| DynamoDB | On-demand with 1-day PITR | On-demand with 7-day PITR and deletion protection |
| CloudWatch Logs | 7 days per app process | 30 days per app process |
| RabbitMQ | One private node | Same one-node design; not HA |

Both profiles use `pk`/`sk`, `archive-pending-index`, `tenant-latest-index`, and
`expires_at` TTL; DynamoDB encrypts at rest with its default AWS-owned key. The
S3 bucket uses SSE-S3, bucket-owner enforcement, HTTPS-only access, all four
public-access blocks, and versioning. It denies writes without explicit
`AES256`. There is no S3 Object Lock or lifecycle expiration; budget for
versions and remove or retain them deliberately. A private HTTPS ALB terminates
TLS; the ALB to API hop is HTTP on port 8000 in the VPC, allowed only from the
ALB security group. There is no public API, broker listener, dashboard, or
autoscaler. Archive and control are kept singleton with stop-first rolling
settings; do not run extra tasks for those roles.

## Before Planning

- Obtain approval for the account, region, time box, spend, and deployment and
  teardown roles. Check RDS 15 instance class and gp3 orderability, subnet IP
  capacity, service quotas, and the account's ECS service-linked role. Even
  with zero ECS tasks, RDS, the ALB, and any EC2 host and attached storage can
  incur charges. Include logs, requests, backups, versions, and existing
  endpoints or NAT/transfer in the budget; no free-tier or quota assumptions.
- Supply one DNS-enabled VPC, two private IPv4 subnets in different AZs with
  enough addresses for RDS, ALB and task ENIs, and an existing **dedicated**
  same-VPC operator security group. Attach the operator group only to trusted
  administration and smoke clients; it is the allowed source for HTTPS 443,
  PostgreSQL 5432, and MQTT/TLS 8883. Ensure those clients have outbound rules
  for the same destinations. No SSH, management UI, or plaintext broker ports
  are opened. Review actual routes and NACLs; subnet IP mapping checks are not
  a private-route check.
- Provide a working HTTPS path from both private subnets to ECR API/registry,
  CloudWatch Logs, Secrets Manager, S3 (including ECR layers), and DynamoDB.
  For an endpoint-based VPC, use private DNS on the interface endpoints and
  existing S3/DynamoDB gateway endpoints on both route tables. Set
  `https_egress_cidrs` to the destinations of the interface endpoints and open
  their security groups to the created `*-https-egress` group. If using NAT,
  allow the actual external destination ranges, not the NAT IP; a broad TCP
  443 range requires separately approved egress controls. Review endpoint
  policies, including archive startup operations and ECR layer pulls. The
  root does not create subnets, routes, NAT, or endpoints.
- Provide an issued, client-trusted ACM certificate for the private API
  hostname and create its private DNS alias/CNAME to `api_load_balancer_dns`
  after provisioning. Provide an approved OIDC issuer, audience, and RSA
  public key. The current API verifies RS256 against that key; it does not
  discover or rotate keys. The operator must provision test subject membership.
- Provide an existing same-account, same-region private ECR repository and
  approved `linux/amd64` **digest** built from this app's Dockerfile and the
  matching source/migrations. The task definition assumes UID/GID 10001,
  `/bin/sh`, writable `/tmp` for CA setup in DB-backed roles, and the packaged
  API and worker commands. Verify provenance and scan/signature approvals
  outside this root; keep deployed and rollback digests through lifecycle
  cleanup. No repository, image build, upload, or tag resolution is included.
- Provide the existing secret ARNs below and require all four S3 public-access
  blocks at the account or organization level. The current archive runtime
  **reapplies** bucket-level blocks on startup, so its role requires
  `s3:PutBucketPublicAccessBlock` on that bucket. The higher-level block is the
  backstop because that permission can also remove the bucket block. Before
  removing the grant, change AWS startup in a reviewed app image to check
  rather than update the existing bucket blocks.
- Use an existing encrypted, versioned, private S3 backend with lockfile
  permissions. Use a different state key per deployment and an approved
  short-lived operator identity; never put credentials in backend config,
  plans, or variables. State includes resource metadata and secret **ARNs**,
  not the values; still restrict state, lockfiles, saved plans and old state
  versions. Defer provider lockfile generation/review to the approved runner.

## Plan And Stage

On an approved operator runner with Terraform 1.10+, use the templates in
[`examples/`](examples/) for `private/demo.tfvars` and `private/demo.tfbackend`.
Replace all placeholder IDs, ARNs, CIDRs, device IDs and image digests. Leave
`run_services=false` for the first plan. Use separate inputs, prefix, state key,
and an initialized working directory for `prod-like`.

```sh
cd infra/aws
terraform init -backend-config=private/demo.tfbackend
terraform plan -input=false -var-file=private/demo.tfvars -out=private/demo.tfplan
terraform show private/demo.tfplan
```

This is an optional plan, not deployed evidence. Review the plan with the
operator; any later apply needs separate authorization. Start with zero tasks
so the operator can finish DB, DNS, TLS and broker bootstrap. When the services
are ready to start, set `run_services=true` and produce a new plan. Do not
enable the tasks just because the foundational resources exist.

### PostgreSQL Bootstrap

The RDS primary credential is managed by RDS in Secrets Manager and is for
the DBA only. Do **not** run `herbie-db-migrate --provision`: it insists on
`pg_roles.rolsuper`, which an RDS `rds_superuser` does not have. This candidate
uses 15, not Compose's 16: on PostgreSQL 16+ a non-superuser role creator can
receive an automatic membership that the current migrator rejects and the
creator cannot revoke. Moving to 16+ requires an RDS-aware migration change
that distinguishes the exact trusted admin-only grant from unsafe membership,
while preserving login, ownership and RLS checks; do not weaken those checks
or hand the app an admin login. RDS Extended Support enrollment is disabled;
confirm standard support for 15 and review an upgrade before it ends.

After RDS is available, the approved DBA runs the fresh-database-only script
from a trusted client using the AWS RDS CA bundle and the actual RDS hostname
(`RDS_HOST`, `RDS_CA` below). It checks the server identity/configuration,
creates the two unprivileged roles, prompts for different passwords, and sets
database grants without storing passwords in Terraform or SQL history.

```sh
psql -X -W "host=${RDS_HOST} dbname=herbie user=herbie_bootstrap sslmode=verify-full sslrootcert=${RDS_CA}" \
  -f postgres-bootstrap.sql
```

Verify both roles have `LOGIN`, no privileged role attributes and no role
memberships; `herbie_api` must own no objects. From a controlled host with DB
access, run `herbie-db-migrate` **without** `--provision` using the approved
image and `HERBIE_MIGRATION_DATABASE_URL` for `herbie_migrator`, with the RDS
host, trusted CA path accessible to that process, and `verify-full`. Check the
migration history. Use the migrator login and explicit transaction-local
`app.tenant_id` for RLS-protected synthetic tenant and membership setup; seed
the principal with the exact token issuer and subject. Register the test site,
charger and connector through the authorized API before asserting latest fleet
state. Never put the bootstrap or migration credentials in service secrets.

### One-Node Broker

With `broker_host` set, Terraform creates a private EC2 host (IMDSv2, encrypted
20 GiB root, no SSH key) and writes only the RabbitMQ config and a disabled
systemd unit. It needs an approved same-region x86-64 EBS-backed Linux AMI with
cloud-init, systemd, Docker at `/usr/bin/docker`, and a working Session Manager
agent. Use an existing reviewed instance profile limited to Session Manager and,
if pulling there, that exact RabbitMQ ECR repo. Provide approved HTTPS access
for the SSM agent. The unit refuses to pull; prefetch the exact digest from
approved ECR (or preload it in the AMI). Use an approved RabbitMQ image with the
official image runtime layout and a tested MQTT plugin (the local topology uses
RabbitMQ 4.1.4). No Amazon MQ compatibility is claimed.

Through the approved operator channel, place the broker CA, full server chain,
and private key at `/etc/herbie-broker/tls/{ca.pem,server.pem,server.key}` and
the reviewed definitions at `/etc/herbie-broker/definitions.json` on the host.
Use restrictive ownership and permissions readable by the pinned RabbitMQ
container UID/GID; don't store keys, password hashes, live definitions, or
passwords in Git, user data, state, or session transcripts. Point an approved
private broker DNS name at `broker_private_ip`. The certificate SAN must match
that name. DNS, certificate issuance/rotation, and definitions generation are
operator-owned. Use the `/` vhost, TLS listeners only, no anonymous or guest
user, and explicit, separate logins for telemetry, control and each device.

| Identity | Required permissions |
|---|---|
| Telemetry AMQP | Declare `herbie.telemetry.v1`, `herbie.control.v1`, `herbie.telemetry.retry.v1`, `herbie.telemetry.dead.v1`, `herbie.telemetry.retry` and `herbie.dead-letter`; bind queues to their source exchanges, consume telemetry, publish retries, and allow the named dead-letter exchanges (including `amq.topic` for retry). Scope to those resources. |
| Control AMQP | Declare, bind and consume `herbie.control.v1`; read the binding from `amq.topic` and publish only the registered `down.commands` routes there. Allow its `herbie.v1.tenants.*.chargers.*.up.control.#` binding. |
| Each device | Configure only its fixed MQTT subscription queue (e.g. `mqtt-subscription-herbie-<charger-uuid>qos1` for the simulator client ID and QoS 1); resource read/write limited to that queue and `amq.topic`. No tags, wildcard device bindings, or worker privileges. |

On `amq.topic`, the per-device **topic** permissions must use anchored, escaped
exact routing keys (RabbitMQ converts `/` to `.`). For canonical UUIDs `T` and
`C`, allow write only to `herbie.v1.tenants.T.chargers.C.up.telemetry` and, if
needed, `herbie.v1.tenants.T.chargers.C.up.control.ack`. Allow read only to
`herbie.v1.tenants.T.chargers.C.down.commands`. For example, the combined write
pattern is `\Aherbie\.v1\.tenants\.T\.chargers\.C\.up\.(?:telemetry|control\.ack)\z`
with `T` and `C` replaced by that device's IDs. Verify that cross-device and
anonymous access fail; the app's static allowlist does not replace broker ACLs.

After preloading the digest and reviewing the mounts and ACLs, enable the unit
through the approved broker-host session:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now herbie-rabbitmq
sudo docker exec herbie-rabbitmq rabbitmq-diagnostics listeners
```

The unit limits container CPU, memory and local log rotation, and exposes only
AMQP/TLS 5671 from the two worker groups and MQTT/TLS 8883 from the operator
group. `verify_none` on the server means it doesn't require client certificates;
clients must verify the broker name and trust chain and authenticate with
dedicated credentials. Keep the test to one registered device and monitor
queue depth/disk. The Docker volume survives restarts on that instance only;
replacement or termination can lose undrained queues. Review config/digest
changes as host replacements. Definitions import does not revoke old users
omitted from the new file; revoke them explicitly. Broker logs are bounded
locally, not shipped to CloudWatch by this root.

With `broker_host=null`, attach `broker_security_group_id` to an approved
existing private, single-node RabbitMQ ENI in this VPC. Audit any other groups
on the ENI, and require the same TLS, DNS and ACL setup. This root does not
manage that broker's runtime, data, or teardown.

### Runtime Settings

Use raw Secrets Manager `SecretString` values, not JSON wrappers. Terraform
passes full ARNs to per-process execution roles; ECS injects only the listed
values. Use the AWS-managed `aws/secretsmanager` key. Customer-managed keys
require reviewed `kms:Decrypt` grants and key policy updates not included here.

| `secret_arns` key | Runtime value and consumer |
|---|---|
| `database_url` | `HERBIE_DATABASE_URL` for API, telemetry, and control: `postgresql://herbie_api:<url-encoded-password>@<RDS-host>:5432/herbie`. Do not override TLS options in the URL; tasks set `PGSSLMODE=verify-full` and `PGSSLROOTCERT=/tmp/herbie-rds-ca.pem`. |
| `rds_ca_pem` | Official regional RDS CA bundle PEM for those three tasks. A startup command writes it under `/tmp`; no app image edit is needed for mounting trust. |
| `telemetry_amqp`, `control_amqp` | Separate `HERBIE_AMQP_URL` values: `amqps://<user>:<url-encoded-password>@<broker-DNS>:5671/%2F?cafile=/tmp/herbie-broker-ca.pem`. Do not set `no_verify_ssl`. |
| `broker_ca_pem` | TLS trust CA PEM for telemetry and control, not the server key. The launcher writes `/tmp/herbie-broker-ca.pem`. |
| `oidc_public_key` | `HERBIE_OIDC_PUBLIC_KEY` for API; RSA verification PEM only, not the issuer's signing key. |

The archive task receives no secrets. Account-wide controls and scoped IAM
still matter: task roles authorize API reads, telemetry transactional writes,
and archive reads/receipts and object access separately. No task may create the
DynamoDB table/bucket, alter TTL, or delete data. Control has no AWS data API
permissions. The app uses ECS task credentials; do not inject static AWS keys.
Secret changes take effect on fresh tasks, not in running tasks; coordinate
rotation and an approved ECS rollout with the DB/broker operator.

Set `HERBIE_REGISTERED_DEVICES` through `registered_devices` (same canonical
UUID pairs used in the broker ACLs) and set `oidc_issuer` and `oidc_audience`.
Terraform wires the AWS table, bucket, and native regional HTTPS DynamoDB/S3
endpoints. Don't set either `HERBIE_*_ENDPOINT` to blank, a string `None`, or
omit it: [current Pydantic settings](../../backend/src/herbie/config.py) leave
blank as `""` and default omitted values to loopback. The explicit S3 endpoint
uses supported path-style addressing for this regional general-purpose bucket.
To switch to SDK endpoint resolution, first ship an app change: either make
blank endpoint settings resolve to actual `None` and explicitly pass blanks,
or default the endpoint fields to `None` outside local and omit the overrides.
Leave `HERBIE_S3_KMS_KEY_ID` unset and both
`HERBIE_S3_ALLOW_*` emulator bypasses false; all archive uploads use `AES256`.

## Smoke And Teardown

1. Before enabling tasks, confirm verified PostgreSQL and broker TLS, exact
   device ACLs, populated Secrets Manager versions, an `ACTIVE` table with
   active GSIs and `expires_at` TTL `ENABLING` or `ENABLED`, and the S3 public
   blocks, versioning and encryption controls. Allow S3 versioning to propagate
   before writing. After startup, check ECS events and per-role logs; the API's
   `/health/live` and task state are not downstream readiness checks.
2. From the private smoke client, generate one synthetic event with the
   existing simulator (same seed and topology for identity and publication).
   Derive the tenant/charger UUIDs before provisioning the registry and ACLs;
   example IDs in the profiles are placeholders. Inject the device password
   through the approved operator environment, never an argument or log.

   ```sh
   herbie-simulator --mqtt --mqtt-host "$BROKER_DNS" --mqtt-port 8883 \
     --mqtt-tls --mqtt-ca-file "$BROKER_CA" --seed herbie-aws-smoke \
     --tenants 1 --chargers-per-tenant 1 --rounds 1 --connection-count 1 \
     --message-rate 1 --reporting-mode synchronized
   ```

3. A PUBACK proves only broker receipt. Using a separate approved observation
   role, read the DynamoDB event by `TENANT#<T>#CHARGER#<C>#CONNECTOR#0001` `pk`
   and `EVENT#<message-id>` `sk`;
   independently read the referenced S3 object version, verify `AES256`, gzip
   content and the canonical SHA-256 against the archive receipt. Check the
   authenticated API separately. Record the revision, digests, runtime, tier
   placement and nonsecret evidence; do not log DSNs, device passwords, or tokens.
4. Before teardown, stop publishers, drain and confirm archive writes, and set
   `run_services=false` in a reviewed change. Roll back a failed deploy by
   planning against the last known compatible digest/settings; do not assume
   rollback undoes migrations or replaces the broker without losing queues.
   Back up as approved and reconcile known records in an isolated restore
   before deleting temporary data. No restore automation or result is supplied.
5. Remove attached external broker-group references and expire or export data
   as authorized. To remove the archive bucket, explicitly empty **all object
   versions and delete markers**; `force_destroy` is false. For `prod-like`,
   apply a separately authorized change with
   `allow_prod_like_data_destroy=true`, verify deletion protection is off, and
   review the retained final RDS snapshot and unique identifier. `demo` skips
   the final snapshot. Review a saved `terraform plan -destroy` for the correct
   state and profile before any separately approved destruction. Check for
   leftover snapshots/backups, ENIs, logs, broker storage and private DNS
   records; retire profile-specific secrets and state versions per policy.
   Do not delete operator-owned shared network, artifacts, state bucket or PKI.

No availability, elasticity, restore, or live smoke result is implied by this
configuration. Verification and any cloud operation are deferred to the
approved operator.
