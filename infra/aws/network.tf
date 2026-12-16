data "aws_vpc" "selected" {
  id = var.vpc_id
}

data "aws_subnet" "private" {
  for_each = var.private_subnet_ids
  id       = each.key
}

data "aws_security_group" "operator" {
  id = var.operator_security_group_id
}

data "aws_prefix_list" "regional" {
  for_each = toset(["s3", "dynamodb"])
  name     = "com.amazonaws.${var.region}.${each.key}"
}

locals {
  private_flows = merge(
    { for role in local.db_roles : "${role}-postgres" => { from = role, to = "postgres", port = 5432 } },
    { for role in local.broker_roles : "${role}-amqps" => { from = role, to = "broker", port = 5671 } },
    {
      alb-api           = { from = "alb", to = "api", port = 8000 }
      operator-alb      = { from = "operator", to = "alb", port = 443 }
      operator-postgres = { from = "operator", to = "postgres", port = 5432 }
      operator-mqtt     = { from = "operator", to = "broker", port = 8883 }
    }
  )
}

resource "aws_security_group" "boundary" {
  for_each = setunion(local.roles, toset(["alb", "postgres", "broker", "https-egress"]))

  name        = "${var.name_prefix}-${each.key}"
  description = "H.E.R.B.I.E. ${each.key} network boundary"
  vpc_id      = data.aws_vpc.selected.id

  lifecycle {
    precondition {
      condition = (
        data.aws_vpc.selected.enable_dns_support && data.aws_vpc.selected.enable_dns_hostnames &&
        data.aws_security_group.operator.vpc_id == var.vpc_id &&
        alltrue([for subnet in data.aws_subnet.private : subnet.vpc_id == var.vpc_id && !subnet.map_public_ip_on_launch]) &&
        length(distinct([for subnet in data.aws_subnet.private : subnet.availability_zone_id])) == 2
      )
      error_message = "Use a DNS-enabled VPC with the operator group and two subnets in different AZs without public IP mapping."
    }
  }
}

resource "aws_vpc_security_group_ingress_rule" "private" {
  for_each = local.private_flows

  security_group_id            = aws_security_group.boundary[each.value.to].id
  referenced_security_group_id = each.value.from == "operator" ? data.aws_security_group.operator.id : aws_security_group.boundary[each.value.from].id
  ip_protocol                  = "tcp"
  from_port                    = each.value.port
  to_port                      = each.value.port
  description                  = each.key
}

resource "aws_vpc_security_group_egress_rule" "private" {
  for_each = { for key, flow in local.private_flows : key => flow if flow.from != "operator" }

  security_group_id            = aws_security_group.boundary[each.value.from].id
  referenced_security_group_id = aws_security_group.boundary[each.value.to].id
  ip_protocol                  = "tcp"
  from_port                    = each.value.port
  to_port                      = each.value.port
  description                  = each.key
}

resource "aws_vpc_security_group_egress_rule" "https" {
  for_each = var.https_egress_cidrs

  security_group_id = aws_security_group.boundary["https-egress"].id
  cidr_ipv4         = each.key
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  description       = "HTTPS to approved egress destinations"
}

resource "aws_vpc_security_group_egress_rule" "regional" {
  for_each = data.aws_prefix_list.regional

  security_group_id = aws_security_group.boundary["https-egress"].id
  prefix_list_id    = each.value.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  description       = "HTTPS to regional ${each.key}"
}
