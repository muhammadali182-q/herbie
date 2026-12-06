terraform {
  required_version = ">= 1.10, < 2.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.28.0"
    }
  }

  backend "s3" {
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.account_id]

  default_tags {
    tags = {
      Project     = "herbie"
      Profile     = var.profile
      Environment = var.name_prefix
      ManagedBy   = "Terraform"
    }
  }
}

locals {
  prod_like    = var.profile == "prod-like"
  protect_data = local.prod_like && !var.allow_prod_like_data_destroy

  roles        = toset(["api", "telemetry", "archive", "control"])
  db_roles     = toset(["api", "telemetry", "control"])
  broker_roles = toset(["telemetry", "control"])
  singletons   = toset(["archive", "control"])

  ecr_registry = "${var.account_id}.dkr.ecr.${var.region}.amazonaws.com"
  app_image    = "${local.ecr_registry}/${var.app_image.repository}@${var.app_image.digest}"
}
