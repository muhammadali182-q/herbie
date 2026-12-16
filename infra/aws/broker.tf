resource "aws_instance" "broker" {
  count = var.broker_host == null ? 0 : 1

  ami                         = var.broker_host.ami_id
  instance_type               = "t3.small"
  subnet_id                   = var.broker_host.subnet_id
  iam_instance_profile        = var.broker_host.instance_profile_name
  associate_public_ip_address = false
  vpc_security_group_ids = [
    aws_security_group.boundary["broker"].id,
    aws_security_group.boundary["https-egress"].id,
  ]

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  credit_specification {
    cpu_credits = "standard"
  }

  root_block_device {
    encrypted             = true
    volume_type           = "gp3"
    volume_size           = 20
    delete_on_termination = true
  }

  # No TLS keys, credentials or live definitions in user data. The unit is not started here.
  user_data_replace_on_change = true
  user_data = format("#cloud-config\n%s", yamlencode({
    write_files = [
      for destination, text in {
        "/etc/herbie-broker/rabbitmq.conf"           = file("${path.module}/broker/rabbitmq.conf")
        "/etc/herbie-broker/enabled_plugins"         = file("${path.module}/broker/enabled_plugins")
        "/etc/systemd/system/herbie-rabbitmq.service" = templatefile("${path.module}/broker/herbie-rabbitmq.service.tftpl", {
          image = "${local.ecr_registry}/${var.broker_host.image_repository}@${var.broker_host.image_digest}"
        })
      } : { path = destination, content = text, owner = "root:root", permissions = "0644" }
    ]
  }))

  tags = { Name = "${var.name_prefix}-broker" }

  depends_on = [aws_vpc_security_group_egress_rule.https, aws_vpc_security_group_egress_rule.regional]
}
