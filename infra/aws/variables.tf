variable "profile" {
  description = "Sizing and data-protection profile. Local development stays in Compose."
  type        = string
  nullable    = false

  validation {
    condition     = contains(["demo", "prod-like"], var.profile)
    error_message = "Select demo or prod-like."
  }
}

variable "name_prefix" {
  description = "Unique, short prefix for one deployment and its teardown."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,21}[a-z0-9]$", var.name_prefix)) && !strcontains(var.name_prefix, "--")
    error_message = "Use 4-23 lowercase letters, digits, and single hyphens, starting with a letter and ending in a letter or digit."
  }
}

variable "region" {
  description = "Single commercial AWS region for the workload."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^(af|ap|ca|eu|il|me|mx|sa|us)-[a-z]+-[1-9][0-9]*$", var.region))
    error_message = "Use a commercial AWS region such as us-east-1."
  }
}

variable "account_id" {
  description = "Approved AWS account for the workload, ECR repositories, and secret references."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Provide the 12-digit workload account ID."
  }
}

variable "vpc_id" {
  description = "Existing approved VPC ID."
  type        = string
  nullable    = false
}

variable "private_subnet_ids" {
  description = "Two existing private IPv4 subnets in distinct Availability Zones."
  type        = set(string)
  nullable    = false

  validation {
    condition     = length(var.private_subnet_ids) == 2
    error_message = "Supply exactly two distinct private subnet IDs."
  }
}

variable "operator_security_group_id" {
  description = "Existing same-VPC source group for the trusted API client, DB bootstrap, and MQTT smoke runner."
  type        = string
  nullable    = false
}

variable "https_egress_cidrs" {
  description = "Approved IPv4 HTTPS destinations for interface endpoints or a controlled NAT path. Regional S3 and DynamoDB prefix lists are allowed separately."
  type        = set(string)
  nullable    = false

  validation {
    condition     = length(var.https_egress_cidrs) > 0 && alltrue([for cidr in var.https_egress_cidrs : can(cidrnetmask(cidr))])
    error_message = "Supply at least one approved IPv4 CIDR for HTTPS egress."
  }
}

variable "api_certificate_arn" {
  description = "An issued ACM certificate in this account/region for the operator-owned private API hostname."
  type        = string
  nullable    = false

  validation {
    condition     = startswith(var.api_certificate_arn, "arn:aws:acm:${var.region}:${var.account_id}:certificate/")
    error_message = "Provide an ACM certificate ARN from the workload account and region."
  }
}

variable "app_image" {
  description = "Existing reviewed linux/amd64 app image in same-region private ECR. Keep deployed and rollback digests from expiring."
  type = object({
    repository = string
    digest     = string
  })
  nullable = false

  validation {
    condition = (
      can(regex("^[a-z0-9]+([._/-][a-z0-9]+)*$", var.app_image.repository)) &&
      can(regex("^sha256:[a-f0-9]{64}$", var.app_image.digest))
    )
    error_message = "Provide a private ECR repository name and a sha256 digest (not a tag or URL)."
  }
}

variable "secret_arns" {
  description = "Full ARNs of distinct operator-owned Secrets Manager entries. Supply references only, never values."
  type = object({
    database_url    = string
    rds_ca_pem      = string
    telemetry_amqp  = string
    control_amqp    = string
    broker_ca_pem   = string
    oidc_public_key = string
  })
  nullable = false

  validation {
    condition = (
      length(distinct(values(var.secret_arns))) == length(values(var.secret_arns)) &&
      alltrue([for arn in values(var.secret_arns) : can(regex(
        "^arn:aws:secretsmanager:${var.region}:${var.account_id}:secret:[A-Za-z0-9/_+=.@-]+-[A-Za-z0-9]{6}$", arn
      ))])
    )
    error_message = "Use distinct full Secrets Manager ARNs (including the suffix) in the workload region and account."
  }
}

variable "oidc_issuer" {
  description = "Expected HTTPS OIDC issuer. The API verifies tokens with a configured public key, not discovery."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^https://[^[:space:]]+$", var.oidc_issuer))
    error_message = "Provide the exact HTTPS issuer string."
  }
}

variable "oidc_audience" {
  description = "Expected OIDC token audience."
  type        = string
  nullable    = false

  validation {
    condition     = length(trimspace(var.oidc_audience)) > 0
    error_message = "Provide a nonblank OIDC audience."
  }
}

variable "registered_devices" {
  description = "Synthetic canonical tenant UUID/charger UUID pairs; must match private broker ACLs."
  type        = set(string)
  default     = []
  nullable    = false

  validation {
    condition = alltrue([for device in var.registered_devices : can(regex(
      "^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", device
    ))])
    error_message = "Use canonical lowercase tenant UUID/charger UUID pairs."
  }
}

variable "db_instance_class" {
  description = "Orderable RDS PostgreSQL instance class in the selected region."
  type        = string
  default     = "db.t4g.micro"
  nullable    = false
}

variable "run_services" {
  description = "Enable ECS tasks only after DB, broker, trust, and runtime secrets are ready."
  type        = bool
  default     = false
  nullable    = false

  validation {
    condition     = !var.run_services || length(var.registered_devices) > 0
    error_message = "Starting services requires at least one registered device."
  }
}

variable "allow_prod_like_data_destroy" {
  description = "Remove RDS and DynamoDB deletion protection in a separate reviewed change before teardown."
  type        = bool
  default     = false
  nullable    = false
}

variable "broker_host" {
  description = "Optional private RabbitMQ EC2 host using a reviewed AMI, instance profile, and same-region ECR image. Null requires an existing private broker."
  type = object({
    ami_id                = string
    subnet_id             = string
    instance_profile_name = string
    image_repository      = string
    image_digest          = string
  })
  default = null

  validation {
    condition = var.broker_host == null ? true : (
      contains(var.private_subnet_ids, var.broker_host.subnet_id) &&
      can(regex("^ami-[0-9a-f]+$", var.broker_host.ami_id)) &&
      can(regex("^[a-z0-9]+([._/-][a-z0-9]+)*$", var.broker_host.image_repository)) &&
      can(regex("^sha256:[a-f0-9]{64}$", var.broker_host.image_digest))
    )
    error_message = "Use one of the private subnets, an approved AMI ID, and a broker ECR repository and sha256 digest."
  }
}
