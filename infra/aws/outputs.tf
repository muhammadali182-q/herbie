output "postgres_host" {
  description = "Private RDS hostname for TLS-verified operator provisioning and service DSNs."
  value       = aws_db_instance.postgres.address
}

output "telemetry_table" {
  description = "DynamoDB table name for smoke observation."
  value       = aws_dynamodb_table.telemetry.name
}

output "archive_bucket" {
  description = "Private archive bucket name for smoke observation."
  value       = aws_s3_bucket.archive.bucket
}

output "api_load_balancer_dns" {
  description = "Private ALB DNS target for the certificate-matching operator hostname."
  value       = aws_lb.api.dns_name
}

output "broker_security_group_id" {
  description = "Broker listener boundary. Attach to a vetted private broker ENI if not using the optional EC2 host."
  value       = aws_security_group.boundary["broker"].id
}

output "broker_instance_id" {
  description = "Optional private broker host for the approved operator session."
  value       = one(aws_instance.broker[*].id)
}

output "broker_private_ip" {
  description = "Optional broker host private IPv4 for a certificate-matching private DNS record."
  value       = one(aws_instance.broker[*].private_ip)
}
