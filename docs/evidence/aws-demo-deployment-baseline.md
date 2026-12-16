# AWS Demo Deployment Baseline

Status: **Blocked, not deployed.**

The Terraform candidate and approval steps are in the [AWS runbook](../../infra/aws/README.md).
The current Windows workstation does not have Terraform or the AWS CLI, and
an approved AWS account, region, role, and budget have not been supplied.
No AWS plan/apply, MQTT smoke, scale observation, or destroy was observed.

Offline Terraform validation passed on a hosted Linux runner at
[`9909134869d06f3560c38c4cc2927fafd84c04e0`](https://github.com/muhammadali182-q/herbie/commit/9909134869d06f3560c38c4cc2927fafd84c04e0)
in [Terraform Validate `47709839753`](https://github.com/muhammadali182-q/herbie/actions/runs/47709839753).
Initialization disabled the state backend. No AWS credentials, provider plan,
account checks, or cloud API changes were used as evidence.

After approval, record the exact commit and hosted or operator-run output,
apply time, independent MQTT/DynamoDB/S3 receipts, destroy time, and residual
resources. Neither local emulators nor Terraform validation close QR-008.
