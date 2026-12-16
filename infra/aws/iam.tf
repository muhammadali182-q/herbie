locals {
  ecs_trust = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:ecs:${var.region}:${var.account_id}:*" }
      }
    }]
  })

  db_secrets = {
    HERBIE_DATABASE_URL = var.secret_arns.database_url
    HERBIE_RDS_CA_PEM   = var.secret_arns.rds_ca_pem
  }
  task_secrets = {
    api = merge(local.db_secrets, {
      HERBIE_OIDC_PUBLIC_KEY = var.secret_arns.oidc_public_key
    })
    telemetry = merge(local.db_secrets, {
      HERBIE_AMQP_URL      = var.secret_arns.telemetry_amqp
      HERBIE_BROKER_CA_PEM = var.secret_arns.broker_ca_pem
    })
    archive = {}
    control = merge(local.db_secrets, {
      HERBIE_AMQP_URL      = var.secret_arns.control_amqp
      HERBIE_BROKER_CA_PEM = var.secret_arns.broker_ca_pem
    })
  }

  table_arn  = aws_dynamodb_table.telemetry.arn
  bucket_arn = aws_s3_bucket.archive.arn
  describe_telemetry = {
    Effect   = "Allow"
    Action   = ["dynamodb:DescribeTable", "dynamodb:DescribeTimeToLive"]
    Resource = local.table_arn
  }

  task_statements = {
    api = [
      { Effect = "Allow", Action = "dynamodb:GetItem", Resource = local.table_arn },
      {
        Effect   = "Allow"
        Action   = "dynamodb:Query"
        Resource = "${local.table_arn}/index/tenant-latest-index"
      },
    ]
    telemetry = [
      local.describe_telemetry,
      { Effect = "Allow", Action = "dynamodb:GetItem", Resource = local.table_arn },
      {
        # DynamoDB authorizes transactions by their component item operations.
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem", "dynamodb:UpdateItem"]
        Resource = local.table_arn
        Condition = {
          "ForAnyValue:StringEquals" = { "dynamodb:EnclosingOperation" = "TransactWriteItems" }
        }
      },
    ]
    archive = [
      local.describe_telemetry,
      { Effect = "Allow", Action = "dynamodb:UpdateItem", Resource = local.table_arn },
      {
        Effect   = "Allow"
        Action   = "dynamodb:Query"
        Resource = "${local.table_arn}/index/archive-pending-index"
      },
      {
        # Current archive startup calls HeadBucket and reapplies all four blocks.
        Effect   = "Allow"
        Action   = ["s3:ListBucket", "s3:PutBucketPublicAccessBlock"]
        Resource = local.bucket_arn
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject"]
        Resource = "${local.bucket_arn}/raw/tenant_id=*/*.jsonl.gz"
      },
    ]
  }
}

resource "aws_iam_role" "task" {
  for_each = local.roles

  name               = "${var.name_prefix}-${each.key}-task"
  assume_role_policy = local.ecs_trust
}

resource "aws_iam_role_policy" "task" {
  for_each = local.task_statements

  name   = "runtime"
  role   = aws_iam_role.task[each.key].name
  policy = jsonencode({ Version = "2012-10-17", Statement = each.value })
}

resource "aws_iam_role" "execution" {
  for_each = local.roles

  name               = "${var.name_prefix}-${each.key}-exec"
  assume_role_policy = local.ecs_trust
}

resource "aws_iam_role_policy" "execution" {
  for_each = local.roles

  name = "pull-and-log"
  role = aws_iam_role.execution[each.key].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "ecr:GetAuthorizationToken", Resource = "*" },
      {
        Effect   = "Allow"
        Action   = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
        Resource = "arn:aws:ecr:${var.region}:${var.account_id}:repository/${var.app_image.repository}"
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.task[each.key].arn}:log-stream:${each.key}/${each.key}/*"
      },
    ]
  })
}

resource "aws_iam_role_policy" "secret_injection" {
  for_each = local.db_roles

  name = "inject-runtime-secrets"
  role = aws_iam_role.execution[each.key].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = values(local.task_secrets[each.key])
    }]
  })
}
