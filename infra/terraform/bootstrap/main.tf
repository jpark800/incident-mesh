# The Terraform state bucket and the AWS Budgets alarm (#118), the artifacts bucket (#160) and
# GitHub Actions' deploy role (#172). Its own state stays local, in this folder: the bucket it
# creates holds the other stacks' state. It is applied from this machine only, never by a workflow.
# Destroy it last, and only for a full teardown.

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

# Each deploy's build, under its commit, so a rollback reuses it without building again (#160),
# and the deploy workflows' logs, which stay out of GitHub's public ones (#169). Both for 90 days.
resource "aws_s3_bucket" "artifacts" {
  bucket        = "incimesh-artifacts-${data.aws_caller_identity.me.account_id}-${var.region}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  dynamic "rule" {
    for_each = ["builds", "logs"]
    content {
      id     = rule.value
      status = "Enabled"
      filter {
        prefix = "${rule.value}/"
      }
      expiration {
        days = 90
      }
      abort_incomplete_multipart_upload {
        days_after_initiation = 1
      }
    }
  }
}

output "artifacts_bucket" {
  value = aws_s3_bucket.artifacts.id
}

# GitHub Actions' access (#172): GitHub's OIDC provider and a deploy role that only the repository's
# `staging` environment can assume, so no AWS key is stored in GitHub. The Makefile reads the
# repository's subject with gh; without INCIMESH_GITHUB_REPOSITORY in .env, neither exists.

variable "github_subject" {
  description = "GitHub's OIDC subject for the repository, without the environment. Empty: no deploy role."
  type        = string
  default     = ""
}

locals {
  ci = var.github_subject != ""
  # Every service the five stacks, the deploy's checks and its tests use (#172).
  deploy_services = [
    "apigateway", "bedrock-agentcore", "cloudfront", "cloudwatch", "cognito-idp", "dynamodb",
    "events", "iam", "lambda", "logs", "pipes", "s3", "s3vectors", "scheduler", "secretsmanager",
    "ses", "sns", "sqs", "ssm", "tag",
  ]
}

# GitHub's provider, which AWS trusts without a certificate thumbprint (checked 2026-12-08).
resource "aws_iam_openid_connect_provider" "github" {
  count          = local.ci ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "deploy" {
  count                = local.ci ? 1 : 0
  name                 = "incimesh-github-deploy"
  max_session_duration = 7200
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithWebIdentity"
      Principal = { Federated = aws_iam_openid_connect_provider.github[0].arn }
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = "${var.github_subject}:environment:staging"
        }
      }
    }]
  })
}

# The stacks' services, and none of bootstrap: the role can't change itself or GitHub's provider,
# make long-lived credentials, or remove or loosen the state and artifacts buckets. It can make
# roles for the stacks' functions, so it is as strong as what it deploys; a permissions boundary on
# those roles is left to P4.
resource "aws_iam_role_policy" "deploy" {
  count = local.ci ? 1 : 0
  name  = "deploy"
  role  = aws_iam_role.deploy[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Stacks"
        Effect   = "Allow"
        Action   = [for service in local.deploy_services : "${service}:*"]
        Resource = "*"
      },
      {
        Sid       = "NotItself"
        Effect    = "Deny"
        NotAction = ["iam:Get*", "iam:List*"]
        Resource  = [aws_iam_role.deploy[0].arn, aws_iam_openid_connect_provider.github[0].arn]
      },
      {
        Sid    = "NoLongLivedCredentials"
        Effect = "Deny"
        Action = [
          "iam:CreateUser", "iam:CreateAccessKey", "iam:CreateLoginProfile", "iam:UpdateLoginProfile",
          "iam:CreateServiceSpecificCredential", "iam:CreateOpenIDConnectProvider", "iam:CreateSAMLProvider",
        ]
        Resource = "*"
      },
      {
        Sid    = "BucketsStay"
        Effect = "Deny"
        Action = [
          "s3:DeleteBucket", "s3:DeleteBucketPolicy", "s3:PutBucketPolicy", "s3:PutBucketAcl",
          "s3:PutBucketVersioning", "s3:PutLifecycleConfiguration", "s3:PutBucketPublicAccessBlock",
        ]
        Resource = [aws_s3_bucket.state.arn, aws_s3_bucket.artifacts.arn]
      },
    ]
  })
}

output "deploy_role_arn" {
  value = local.ci ? aws_iam_role.deploy[0].arn : null
}
