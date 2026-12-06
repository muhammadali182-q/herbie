locals {
  dynamodb_environment = {
    HERBIE_DYNAMODB_ENDPOINT        = "https://dynamodb.${var.region}.amazonaws.com"
    HERBIE_DYNAMODB_REGION          = var.region
    HERBIE_DYNAMODB_TELEMETRY_TABLE = aws_dynamodb_table.telemetry.name
  }
  worker_environment = { HERBIE_REGISTERED_DEVICES = jsonencode(sort(tolist(var.registered_devices))) }
  db_environment = {
    PGSSLMODE         = "verify-full"
    PGSSLROOTCERT     = "/tmp/herbie-rds-ca.pem"
    PGCONNECT_TIMEOUT = "5"
  }
  task_environment = {
    api = merge(local.dynamodb_environment, local.db_environment, {
      HERBIE_API_HOST      = "0.0.0.0"
      HERBIE_API_PORT      = "8000"
      HERBIE_CORS_ORIGINS  = "[]"
      HERBIE_OIDC_ISSUER   = var.oidc_issuer
      HERBIE_OIDC_AUDIENCE = var.oidc_audience
    })
    telemetry = merge(local.dynamodb_environment, local.db_environment, local.worker_environment, {
      HERBIE_WORKER_ROLE   = "telemetry"
      HERBIE_AMQP_PREFETCH = "10"
    })
    archive = merge(local.dynamodb_environment, {
      HERBIE_WORKER_ROLE                             = "archive"
      HERBIE_S3_ENDPOINT                             = "https://s3.${var.region}.amazonaws.com"
      HERBIE_S3_REGION                               = var.region
      HERBIE_S3_BUCKET                               = aws_s3_bucket.archive.bucket
      HERBIE_S3_ALLOW_UNENCRYPTED_OBJECTS             = "false"
      HERBIE_S3_ALLOW_UNSUPPORTED_PUBLIC_ACCESS_BLOCK = "false"
      HERBIE_ARCHIVE_BATCH_LIMIT                     = "100"
    })
    control = merge(local.db_environment, local.worker_environment, { HERBIE_WORKER_ROLE = "control" })
  }

  # Materialize public trust bundles without needing a different application image.
  with_trust_bundles = <<-SH
    set -eu
    umask 077
    : "$${HERBIE_DATABASE_URL:?database DSN is required}"
    printf '%s\n' "$${HERBIE_RDS_CA_PEM:?RDS CA PEM is required}" > "$PGSSLROOTCERT"
    unset HERBIE_RDS_CA_PEM
    case "$${HERBIE_WORKER_ROLE:-}" in
      telemetry|control)
        case "$${HERBIE_AMQP_URL:-}" in
          amqps://*) ;;
          *) printf '%s\n' 'HERBIE_AMQP_URL must use amqps' >&2; exit 1 ;;
        esac
        printf '%s\n' "$${HERBIE_BROKER_CA_PEM:?broker CA PEM is required}" > /tmp/herbie-broker-ca.pem
        unset HERBIE_BROKER_CA_PEM
        ;;
    esac
    exec "$@"
  SH
}

resource "aws_cloudwatch_log_group" "task" {
  for_each = local.roles

  name              = "/ecs/${var.name_prefix}/${each.key}"
  retention_in_days = local.prod_like ? 30 : 7
}

resource "aws_ecs_cluster" "app" {
  name = var.name_prefix
}

resource "aws_ecs_task_definition" "app" {
  for_each = local.roles

  family                   = "${var.name_prefix}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.execution[each.key].arn
  task_role_arn            = aws_iam_role.task[each.key].arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name      = each.key
    image     = local.app_image
    user      = "10001:10001"
    essential = true
    command = concat(
      contains(local.db_roles, each.key) ? ["/bin/sh", "-c", local.with_trust_bundles, "--"] : [],
      each.key == "api" ? ["herbie-api"] : ["python", "-m", "herbie.worker"],
    )
    stopTimeout            = 60
    readonlyRootFilesystem = each.key == "archive"
    linuxParameters        = { capabilities = { drop = ["ALL"] } }
    portMappings           = each.key == "api" ? [{ containerPort = 8000, protocol = "tcp" }] : []
    environment = [for name, value in merge(
      { HERBIE_ENVIRONMENT = var.profile, HERBIE_LOG_LEVEL = "INFO" },
      local.task_environment[each.key],
    ) : { name = name, value = value }]
    secrets = [for name, arn in local.task_secrets[each.key] : { name = name, valueFrom = arn }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.task[each.key].name
        awslogs-region        = var.region
        awslogs-stream-prefix = each.key
        mode                  = "non-blocking"
        max-buffer-size       = "4m"
      }
    }
  }])
}

resource "aws_lb" "api" {
  name                       = "${var.name_prefix}-api"
  internal                   = true
  load_balancer_type         = "application"
  drop_invalid_header_fields = true
  subnets                    = var.private_subnet_ids
  security_groups            = [aws_security_group.boundary["alb"].id]
}

resource "aws_lb_target_group" "api" {
  name                 = "${var.name_prefix}-api"
  vpc_id               = data.aws_vpc.selected.id
  target_type          = "ip"
  protocol             = "HTTP"
  port                 = 8000
  deregistration_delay = 30

  health_check {
    path    = "/health/live"
    matcher = "200"
  }
}

resource "aws_lb_listener" "api" {
  load_balancer_arn = aws_lb.api.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.api_certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api.arn
  }
}

resource "aws_ecs_service" "app" {
  for_each = local.roles

  name                                = "${var.name_prefix}-${each.key}"
  cluster                             = aws_ecs_cluster.app.arn
  task_definition                     = aws_ecs_task_definition.app[each.key].arn
  desired_count                       = var.run_services ? (local.prod_like && !contains(local.singletons, each.key) ? 2 : 1) : 0
  launch_type                         = "FARGATE"
  platform_version                    = "1.4.0"
  availability_zone_rebalancing       = local.prod_like && !contains(local.singletons, each.key) ? "ENABLED" : "DISABLED"
  deployment_minimum_healthy_percent = contains(local.singletons, each.key) ? 0 : 100
  deployment_maximum_percent          = contains(local.singletons, each.key) ? 100 : 200
  enable_execute_command              = false
  wait_for_steady_state               = true

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    assign_public_ip = false
    subnets          = var.private_subnet_ids
    security_groups = [
      aws_security_group.boundary[each.key].id,
      aws_security_group.boundary["https-egress"].id,
    ]
  }

  dynamic "load_balancer" {
    for_each = each.key == "api" ? [aws_lb_target_group.api.arn] : []
    content {
      target_group_arn = load_balancer.value
      container_name   = "api"
      container_port   = 8000
    }
  }

  depends_on = [
    aws_lb_listener.api,
    aws_iam_role_policy.task,
    aws_iam_role_policy.execution,
    aws_iam_role_policy.secret_injection,
    aws_db_instance.postgres,
    aws_s3_bucket_policy.archive,
    aws_s3_bucket_ownership_controls.archive,
    aws_s3_bucket_server_side_encryption_configuration.archive,
    aws_s3_bucket_versioning.archive,
    aws_vpc_security_group_ingress_rule.private,
    aws_vpc_security_group_egress_rule.private,
    aws_vpc_security_group_egress_rule.https,
    aws_vpc_security_group_egress_rule.regional,
  ]
}
