# AWS Demo Deployment Baseline

Status: **Blocked, not deployed.**

The Terraform candidate and approval steps are in the [AWS runbook](../../infra/aws/README.md).
The current Windows workstation does not have Terraform or the AWS CLI, and
an approved AWS account, region, role, and budget have not been supplied.
No AWS plan/apply, MQTT smoke, scale observation, or destroy was observed.

After approval, record the exact commit and hosted or operator-run output,
apply time, independent MQTT/DynamoDB/S3 receipts, destroy time, and residual
resources. Neither local emulators nor Terraform validation close QR-008.
