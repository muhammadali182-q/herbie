# ADR-0009: AWS Demo And Prod-Like Profiles

- Status: Proposed
- Date: 2026-12-07
- Requirements: QR-008, QR-010, QR-011, QR-012, LC-001 through LC-003

## Decision

Keep `compose.yaml` as the local profile. Use a Terraform root for a bounded
single-region AWS demo with managed PostgreSQL, DynamoDB, S3, and logs. Use
immutable container images and separate process roles. Keep stateful services
private, use named secrets from an approved operator-owned store, and limit
task permissions to the resources their process needs. The broker remains one
node, not an availability demonstration. A prod-like profile exercises
multi-AZ database and stateless-service settings without claiming HA.

Review budget, identity, encryption, network access, smoke, rollback, and
teardown before applying any plan. Use synthetic data and a distinct AWS
resource prefix. A plan, a local emulator pass, and Terraform validation are
not deployed evidence.

## Acceptance Criteria

- Successfully apply a reviewed demo plan, publish one authenticated MQTT
  event, confirm DynamoDB and S3 acceptance independently, and destroy the
  profile. Record exact runtime, commit, and residual-resource checks.
- Restore a backup in isolation and reconcile known records before deleting
  the temporary resources.
- Observe scale-out and scale-in with queue, latency, and task-count evidence
  before claiming elasticity. No annual availability claim follows.

## Limitations and Follow-up

The current workstation has neither Terraform nor the AWS CLI. No approved
account/role and budget or deployed run has been observed. One-node broker
operation and production-like settings do not verify quorum or failover.
