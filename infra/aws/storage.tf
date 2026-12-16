resource "aws_db_subnet_group" "postgres" {
  name       = "${var.name_prefix}-postgres"
  subnet_ids = var.private_subnet_ids
}

resource "aws_db_instance" "postgres" {
  identifier                  = "${var.name_prefix}-postgres"
  engine                      = "postgres"
  engine_version              = "15"
  engine_lifecycle_support    = "open-source-rds-extended-support-disabled"
  instance_class              = var.db_instance_class
  db_name                     = "herbie"
  username                    = "herbie_bootstrap"
  manage_master_user_password = true
  port                        = 5432
  parameter_group_name        = "default.postgres15" # RDS enforces rds.force_ssl=1 by default on 15+.
  db_subnet_group_name        = aws_db_subnet_group.postgres.name
  vpc_security_group_ids      = [aws_security_group.boundary["postgres"].id]
  publicly_accessible         = false
  multi_az                    = local.prod_like
  storage_encrypted           = true
  storage_type                = "gp3"
  allocated_storage           = 20
  backup_retention_period     = local.prod_like ? 7 : 1
  auto_minor_version_upgrade  = true
  deletion_protection         = local.protect_data
  copy_tags_to_snapshot       = true
  skip_final_snapshot         = !local.prod_like
  final_snapshot_identifier   = local.prod_like ? "${var.name_prefix}-postgres-final" : null
}

resource "aws_dynamodb_table" "telemetry" {
  name                        = "${var.name_prefix}-telemetry"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "pk"
  range_key                   = "sk"
  deletion_protection_enabled = local.protect_data

  dynamic "attribute" {
    for_each = toset(["pk", "sk", "gsi1pk", "gsi1sk", "gsi2pk", "gsi2sk"])
    content {
      name = attribute.value
      type = "S"
    }
  }

  global_secondary_index {
    name            = "archive-pending-index"
    hash_key        = "gsi1pk"
    range_key       = "gsi1sk"
    projection_type = "ALL"
  }

  global_secondary_index {
    name            = "tenant-latest-index"
    hash_key        = "gsi2pk"
    range_key       = "gsi2sk"
    projection_type = "ALL"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  point_in_time_recovery {
    enabled                 = true
    recovery_period_in_days = local.prod_like ? 7 : 1
  }
}

resource "aws_s3_bucket" "archive" {
  bucket_prefix = "${var.name_prefix}-raw-"
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "archive" {
  bucket = aws_s3_bucket.archive.id

  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "archive" {
  bucket = aws_s3_bucket.archive.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_versioning" "archive" {
  bucket = aws_s3_bucket.archive.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "archive" {
  bucket = aws_s3_bucket.archive.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_policy" "archive" {
  bucket = aws_s3_bucket.archive.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "RequireTLS"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.archive.arn, "${aws_s3_bucket.archive.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "RequireExplicitSSES3"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.archive.arn}/*"
        Condition = { StringNotEquals = { "s3:x-amz-server-side-encryption" = "AES256" } }
      }
    ]
  })

  depends_on = [aws_s3_bucket_public_access_block.archive]
}
