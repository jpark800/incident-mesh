# The Terraform state bucket and the AWS Budgets alarm (#118). Its own state stays local, in this
# folder: the bucket it creates holds the other stacks' state. Destroy it last, and only for a
# full teardown.

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.75" }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "incimesh", stack = "bootstrap" }
  }
}

variable "region" {
  type = string
}

variable "budget_email" {
  description = "Where the budget alarm is sent: INCIMESH_BUDGET_EMAIL in .env."
  type        = string
  sensitive   = true
}

variable "monthly_budget_usd" {
  type    = number
  default = 20
}

data "aws_caller_identity" "me" {}

resource "aws_s3_bucket" "state" {
  bucket        = "incimesh-tfstate-${data.aws_caller_identity.me.account_id}-${var.region}"
  force_destroy = true
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Total spend in the account, which runs nothing but IncidentMesh.
resource "aws_budgets_budget" "monthly" {
  name         = "incimesh-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}

output "state_bucket" {
  value = aws_s3_bucket.state.id
}
