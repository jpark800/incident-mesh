# What holds data: DynamoDB tables, the S3 bucket, the S3 Vectors index, the Cognito user pool and
# the SSM parameters. Destroying it loses incidents, memory and users unless retain_data is true.

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 6.75" }
    random = { source = "hashicorp/random", version = "~> 3.7" }
  }
  backend "s3" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "incimesh", stack = "data" }
  }
}

variable "region" {
  type = string
}

variable "ops_email" {
  description = "INCIMESH_BUDGET_EMAIL in .env: where the ops alarms go (#145)."
  type        = string
  sensitive   = true
}

variable "sender_email" {
  description = "INCIMESH_SENDER_EMAIL in .env: what users' emails come from (#154). Empty uses ops_email."
  type        = string
  sensitive   = true
  default     = ""
}

variable "retain_data" {
  description = "Protect the tables and buckets from deletion."
  type        = bool
  default     = false
}

variable "ssm_prefix" {
  type    = string
  default = "/incimesh"
}

variable "slack" {
  description = "Whether .env holds the AWS Slack app's secrets (#132)."
  type        = bool
  default     = false
}

variable "slack_bot_token" {
  description = "SLACK_AWS_BOT_TOKEN in .env. Written to SSM, never to the state."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "slack_signing_secret" {
  description = "SLACK_AWS_SIGNING_SECRET in .env. Written to SSM, never to the state."
  type        = string
  sensitive   = true
  ephemeral   = true
  default     = null
}

variable "google_client_id" {
  description = "GOOGLE_CLIENT_ID in .env: Google sign-in's OAuth client (#142). Empty leaves it off."
  type        = string
  default     = ""
}

variable "google_client_secret" {
  description = "GOOGLE_CLIENT_SECRET in .env. Cognito keeps it with the identity provider, so it is also in the state."
  type        = string
  sensitive   = true
  default     = ""
}

variable "slack_secrets_version" {
  description = "Increase it to write new Slack secrets."
  type        = number
  default     = 2
}

data "aws_caller_identity" "me" {}

locals {
  account = data.aws_caller_identity.me.account_id
}

# DynamoDB: the event log and settings (one table, read with strong consistency), the simulated
# sources' state, and the checkpoints. The main table's stream feeds the outbox Pipe.

resource "aws_dynamodb_table" "main" {
  name                        = "incimesh-approval-test"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "pk"
  range_key                   = "sk"
  stream_enabled              = true
  stream_view_type            = "NEW_IMAGE"
  deletion_protection_enabled = var.retain_data

  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
}

resource "aws_dynamodb_table" "sim" {
  name                        = "incimesh-sim"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "pk"
  range_key                   = "sk"
  deletion_protection_enabled = var.retain_data

  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
}

# The key names langgraph-checkpoint-aws uses.
resource "aws_dynamodb_table" "checkpoints" {
  name                        = "incimesh-checkpoints"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "PK"
  range_key                   = "SK"
  deletion_protection_enabled = var.retain_data

  attribute {
    name = "PK"
    type = "S"
  }
  attribute {
    name = "SK"
    type = "S"
  }
}

# S3: large tool outputs (blobs/) and large checkpoints (checkpoints/).

resource "aws_s3_bucket" "data" {
  bucket        = "incimesh-data-${local.account}-${var.region}"
  force_destroy = !var.retain_data
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket                  = aws_s3_bucket.data.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# The memory: runbooks and past incidents, embedded with Titan Text Embeddings V2.

resource "aws_s3vectors_vector_bucket" "memory" {
  vector_bucket_name = "incimesh-memory-${local.account}"
  force_destroy      = !var.retain_data
}

resource "aws_s3vectors_index" "memory" {
  vector_bucket_name = aws_s3vectors_vector_bucket.memory.vector_bucket_name
  index_name         = "memory"
  data_type          = "float32"
  dimension          = 1024
  distance_metric    = "cosine"
  metadata_configuration {
    non_filterable_metadata_keys = ["document"]
  }
}

# Cognito: sign-in with one-time email codes (#119). Email codes need the Essentials plan and
# sending through SES. Until the SES account leaves the sandbox, SES sends only to verified
# addresses, and the sender address must be verified once, from the email SES sends it.

locals {
  sender_email = var.sender_email != "" ? var.sender_email : var.ops_email
}

resource "aws_sesv2_email_identity" "sender" {
  email_identity = local.sender_email
}

resource "aws_cognito_user_pool" "users" {
  name                     = "incimesh"
  user_pool_tier           = "ESSENTIALS"
  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]
  deletion_protection      = var.retain_data ? "ACTIVE" : "INACTIVE"

  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  # Cognito requires PASSWORD here (checked 2026-12-03). People have no password: an admin adds
  # them, and the dashboard offers only email codes.
  sign_in_policy {
    allowed_first_auth_factors = ["EMAIL_OTP", "PASSWORD"]
  }

  email_configuration {
    email_sending_account = "DEVELOPER"
    source_arn            = aws_sesv2_email_identity.sender.arn
    from_email_address    = local.sender_email
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }
}

# A public client for the dashboard: choice-based sign-in, offering email codes. Admin password
# sign-in needs AWS credentials, so no browser can use it; the deploy check signs in with it.
resource "aws_cognito_user_pool_client" "dashboard" {
  name                          = "dashboard"
  user_pool_id                  = aws_cognito_user_pool.users.id
  generate_secret               = false
  prevent_user_existence_errors = "ENABLED"
  explicit_auth_flows           = ["ALLOW_USER_AUTH", "ALLOW_REFRESH_TOKEN_AUTH", "ALLOW_ADMIN_USER_PASSWORD_AUTH"]
  id_token_validity             = 60
  access_token_validity         = 60
  refresh_token_validity        = 30
  # How long an emailed code can be used, at most: codes sent from the SES sandbox can land in spam,
  # and finding one took longer than the default 3 minutes (#131).
  auth_session_validity = 15
  token_validity_units {
    id_token      = "minutes"
    access_token  = "minutes"
    refresh_token = "days"
  }
}

# The user pool's domain, for managed login (#142): the sign-in page offers email codes, and
# Google once its OAuth client is in .env. Google's OAuth client sends people back to
# https://<domain>.auth.<region>.amazoncognito.com/oauth2/idpresponse. Cognito domains are shared
# by every account in the region, so the prefix comes from a hash of the account's ID: unlikely to
# clash, it doesn't show the ID, and it is the same after the stack is rebuilt, so Google's
# redirect URI never needs changing (#153).
resource "aws_cognito_user_pool_domain" "users" {
  domain                = "incimesh-${substr(sha256(data.aws_caller_identity.me.account_id), 0, 8)}"
  user_pool_id          = aws_cognito_user_pool.users.id
  managed_login_version = 2
}

resource "aws_cognito_identity_provider" "google" {
  count         = var.google_client_id == "" ? 0 : 1
  user_pool_id  = aws_cognito_user_pool.users.id
  provider_name = "Google"
  provider_type = "Google"
  # Cognito fills in the rest of Google's settings itself; they are listed so that a plan shows
  # no change (provider 6.75.0, checked 2026-12-07).
  provider_details = {
    client_id                     = var.google_client_id
    client_secret                 = var.google_client_secret
    authorize_scopes              = "openid email profile"
    attributes_url                = "https://people.googleapis.com/v1/people/me?personFields="
    attributes_url_add_attributes = "true"
    authorize_url                 = "https://accounts.google.com/o/oauth2/v2/auth"
    oidc_issuer                   = "https://accounts.google.com"
    token_request_method          = "POST"
    token_url                     = "https://www.googleapis.com/oauth2/v4/token"
  }
  attribute_mapping = {
    email          = "email"
    email_verified = "email_verified"
    name           = "name"
    username       = "sub"
  }
}

resource "aws_cognito_user_group" "admin" {
  name         = "admin"
  user_pool_id = aws_cognito_user_pool.users.id
  description  = "Can change settings."
}

resource "aws_cognito_user_group" "demo" {
  name         = "demo"
  user_pool_id = aws_cognito_user_pool.users.id
  description  = "Can launch scenarios and act on incidents."
}

# SSM: the intake webhook's bearer token, generated here, and the AWS Slack app's secrets from .env.
# None of them is kept in the state.

ephemeral "random_password" "intake" {
  length  = 40
  special = false
}

resource "aws_ssm_parameter" "intake_token" {
  name             = "${var.ssm_prefix}/intake-token"
  type             = "SecureString"
  value_wo         = ephemeral.random_password.intake.result
  value_wo_version = 1
}

resource "aws_ssm_parameter" "slack_bot_token" {
  count            = var.slack ? 1 : 0
  name             = "${var.ssm_prefix}/slack-bot-token"
  type             = "SecureString"
  value_wo         = var.slack_bot_token
  value_wo_version = var.slack_secrets_version
}

resource "aws_ssm_parameter" "slack_signing_secret" {
  count            = var.slack ? 1 : 0
  name             = "${var.ssm_prefix}/slack-signing-secret"
  type             = "SecureString"
  value_wo         = var.slack_signing_secret
  value_wo_version = var.slack_secrets_version
}

output "table" {
  value = aws_dynamodb_table.main.name
}
output "table_arn" {
  value = aws_dynamodb_table.main.arn
}
output "stream_arn" {
  value = aws_dynamodb_table.main.stream_arn
}
output "sim_table" {
  value = aws_dynamodb_table.sim.name
}
output "sim_table_arn" {
  value = aws_dynamodb_table.sim.arn
}
output "checkpoint_table" {
  value = aws_dynamodb_table.checkpoints.name
}
output "checkpoint_table_arn" {
  value = aws_dynamodb_table.checkpoints.arn
}
output "bucket" {
  value = aws_s3_bucket.data.id
}
output "bucket_arn" {
  value = aws_s3_bucket.data.arn
}
output "vector_bucket" {
  value = aws_s3vectors_vector_bucket.memory.vector_bucket_name
}
output "vector_index" {
  value = aws_s3vectors_index.memory.index_name
}
output "vector_index_arn" {
  value = aws_s3vectors_index.memory.index_arn
}
output "user_pool_id" {
  value = aws_cognito_user_pool.users.id
}
output "user_pool_arn" {
  value = aws_cognito_user_pool.users.arn
}
output "client_id" {
  value = aws_cognito_user_pool_client.dashboard.id
}
output "identity_providers" {
  description = "Who managed login offers: email codes, and Google when it is set up."
  value       = concat(["COGNITO"], [for google in aws_cognito_identity_provider.google : google.provider_name])
}
output "auth_domain" {
  description = "Where managed login is served."
  value       = "${aws_cognito_user_pool_domain.users.domain}.auth.${var.region}.amazoncognito.com"
}
output "oidc_issuer" {
  value = "https://cognito-idp.${var.region}.amazonaws.com/${aws_cognito_user_pool.users.id}"
}
output "slack_secrets_version" {
  value = var.slack_secrets_version
}

output "ssm_prefix" {
  value = var.ssm_prefix
}

# Where IncidentMesh's own alarms go, by email to the operator (#145). It lives here so the email
# subscription, which needs confirming once, survives `make down`. The alarms themselves are in
# demo-env, so `make pause` removes them.

resource "aws_sns_topic" "ops" {
  name = "incimesh-ops"
}

resource "aws_sns_topic_policy" "ops" {
  arn = aws_sns_topic.ops.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sns:Publish"
      Principal = { Service = "cloudwatch.amazonaws.com" }
      Resource  = aws_sns_topic.ops.arn
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.me.account_id } }
    }]
  })
}

resource "aws_sns_topic_subscription" "ops_email" {
  topic_arn = aws_sns_topic.ops.arn
  protocol  = "email"
  endpoint  = var.ops_email
}

output "ops_topic_arn" {
  value = aws_sns_topic.ops.arn
}
