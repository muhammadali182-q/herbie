# Operations And Lifecycle

## Ownership

| Role | Responsibility |
|---|---|
| Release operator | Review image digests, migrations, budget, deploy, rollback, and teardown |
| Database operator | Provision role separation, take backups, reconcile restores, handle retention |
| Security owner | Review tenant memberships, per-device ACLs, credentials, and incidents |
| On-call owner | Triage API, broker, queue age, store errors, and archive lag; escalate to the release operator |
| Tenant owner | Approve scoped exports and deletion, reconcile final charges and invoices |

Assign named owners for the demonstration before starting. Do not give the
runtime a provisioning credential to compensate for missing ownership.

## Deploy And Rollback

Use the [AWS profile runbook](../../infra/aws/README.md) for the reviewed plan,
bootstrap, smoke, and destroy sequence. Use immutable image digests. Apply
additive migrations before enabling new code; keep the old image and ensure
it can read the expanded schema. Do not roll back by dropping applied tables.
If a migration is incompatible with the old image, stop the release and
rehearse restore or an additive correction in isolation before proceeding.

## Incident

1. Capture commit, environment, UTC detection time, affected role and tenant
   scope. Do not put credentials or payloads into the incident record.
2. Review API error and tenant-denial logs, RabbitMQ consumers and queue depth,
   durable DynamoDB receipts, and archive flush state separately. A PUBACK is
   not proof of downstream persistence.
3. Pause the relevant change or synthetic producer. Preserve queues, receipts,
   and reservations. Never release power simply because a command timed out.
4. Recover the role, reconcile accepted message IDs and command versions,
   record timing and duplicates, and identify gaps before closing.

## Restore Drill

Restore a timestamped PostgreSQL backup into a new isolated target; do not
overwrite the source. Restrict the restore target to the operators and ensure
runtime writers cannot connect to it. Reconcile migration versions, tenant
and fleet rows, session events, charge and invoice amounts, and cross-tenant
negative checks. Reconcile hot and archive objects against stable message IDs
if the drill covers other stores. Record start, end, commit, counts and
mismatches, then remove or retain the target according to the approved plan.

## Offboarding And Teardown

1. Confirm the tenant and obtain owner approval. Stop new work while retaining
   the ability to reconcile in-flight payments and commands.
2. Prepare a tenant-scoped export in an isolated account or prefix and obtain
   a checksum receipt. Automated export is not available yet; do not give a
   request-serving user unrestricted store access to work around this gap.
3. Reconcile the final usage period, archive required records, disable human
   membership and exact device credentials, then record retention exceptions.
4. Verify revocation, deny new work and delete only data whose approved
   retention permits deletion. Scheduled production offboarding is untested.
5. For a disposable AWS demo, review a destroy plan, account for versioned
   objects and backups, time teardown, and check for resources left behind.
