# The agent on AgentCore Runtime, deployed as a zip (#116), with the OpenRouter key in AgentCore
# Identity (#120), and what it shares with the Lambdas: the jobs queue, the schedule group, and
# the policy that lets a process use the data stack. Phase 6 adds the Gateway and Policy.

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.75" }
  }
  backend "s3" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "incimesh", stack = "agent" }
  }
}

variable "region" {
  type = string
}

variable "state_bucket" {
  type = string
}

variable "openrouter_api_key" {
  description = "OPENROUTER_API_KEY in .env. Written to AgentCore Identity, never to the state."
  type        = string
  sensitive   = true
  ephemeral   = true
}

variable "openrouter_api_key_version" {
  description = "Increase it to write a new key."
  type        = number
  default     = 1
}

variable "agent_zip" {
  type    = string
  default = "../../../dist/agent.zip"
}

variable "settings" {
  description = "The model settings, as environment variables, shared with the Lambdas."
  type        = map(string)
  default = {
    INCIMESH_MODEL              = "openrouter:openai/gpt-6-luna-20260922"
    INCIMESH_MODEL_PROVIDER     = "openai"
    INCIMESH_REASONING_EFFORT   = "low"
    INCIMESH_EMBEDDING_MODEL    = "openrouter:amazon/titan-embed-text-v2"
    INCIMESH_EMBEDDING_PROVIDER = "amazon-bedrock"
  }
}

variable "slack_channel" {
  description = "INCIMESH_SLACK_CHANNEL in .env: the channel's ID, shared with the local app (#132)."
  type        = string
  default     = ""
}

data "aws_caller_identity" "me" {}

data "terraform_remote_state" "data" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "data.tfstate"
    region = var.region
  }
}

locals {
  account = data.aws_caller_identity.me.account_id
  data    = data.terraform_remote_state.data.outputs
  arn     = "arn:aws:bedrock-agentcore:${var.region}:${local.account}"
}

# The OpenRouter key, and the workload identity the Lambdas read it with. The agent reads it with
# the identity AgentCore Runtime gives it.

resource "aws_bedrockagentcore_api_key_credential_provider" "openrouter" {
  name               = "incimesh-openrouter"
  api_key_wo         = var.openrouter_api_key
  api_key_wo_version = var.openrouter_api_key_version
}

resource "aws_bedrockagentcore_workload_identity" "lambdas" {
  name = "incimesh-lambdas"
}

# Jobs: one FIFO queue, ordered per incident, with a dead-letter queue. A job may wait up to
# 15 minutes for the agent, so a message stays hidden for longer than the jobs Lambda can run.

resource "aws_sqs_queue" "jobs_dead" {
  name                      = "incimesh-jobs-dead.fifo"
  fifo_queue                = true
  message_retention_seconds = 1209600
}

resource "aws_sqs_queue" "jobs" {
  name                       = "incimesh-jobs.fifo"
  fifo_queue                 = true
  visibility_timeout_seconds = 960
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.jobs_dead.arn
    maxReceiveCount     = 3
  })
}

# Timers and later scenario alerts: one-time schedules that send a job to the queue.

resource "aws_scheduler_schedule_group" "jobs" {
  name = "incimesh"
}

resource "aws_iam_role" "scheduler" {
  name = "incimesh-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
      Condition = { StringEquals = { "aws:SourceAccount" = local.account } }
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sqs:SendMessage", Resource = aws_sqs_queue.jobs.arn }]
  })
}

# What every IncidentMesh process may do: the agent and the Lambdas.

resource "aws_iam_policy" "runtime" {
  name = "incimesh-runtime"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem",
          "dynamodb:Query", "dynamodb:BatchGetItem", "dynamodb:BatchWriteItem",
          "dynamodb:TransactWriteItems", "dynamodb:ConditionCheckItem",
        ]
        Resource = [local.data.table_arn, local.data.sim_table_arn, local.data.checkpoint_table_arn]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${local.data.bucket_arn}/*"
      },
      { Effect = "Allow", Action = "s3:ListBucket", Resource = local.data.bucket_arn },
      {
        Effect   = "Allow"
        Action   = ["s3vectors:QueryVectors", "s3vectors:GetVectors", "s3vectors:PutVectors", "s3vectors:DeleteVectors"]
        Resource = local.data.vector_index_arn
      },
      { Effect = "Allow", Action = "sqs:SendMessage", Resource = aws_sqs_queue.jobs.arn },
      {
        Effect   = "Allow"
        Action   = ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule", "scheduler:GetSchedule"]
        Resource = "arn:aws:scheduler:${var.region}:${local.account}:schedule/${aws_scheduler_schedule_group.jobs.name}/*"
      },
      { Effect = "Allow", Action = "iam:PassRole", Resource = aws_iam_role.scheduler.arn },
      {
        Effect   = "Allow"
        Action   = "ssm:GetParametersByPath"
        Resource = "arn:aws:ssm:${var.region}:${local.account}:parameter${local.data.ssm_prefix}"
      },
      {
        Effect = "Allow"
        Action = [
          "bedrock-agentcore:GetWorkloadAccessToken",
          "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
          "bedrock-agentcore:GetResourceApiKey",
        ]
        Resource = [
          "${local.arn}:token-vault/default",
          "${local.arn}:token-vault/default/*",
          "${local.arn}:workload-identity-directory/default",
          "${local.arn}:workload-identity-directory/default/workload-identity/*",
        ]
      },
      {
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = aws_bedrockagentcore_api_key_credential_provider.openrouter.api_key_secret_arn[0].secret_arn
      },
    ]
  })
}

# The agent

resource "aws_s3_bucket" "code" {
  bucket        = "incimesh-code-${local.account}-${var.region}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "code" {
  bucket                  = aws_s3_bucket.code.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_object" "agent" {
  bucket      = aws_s3_bucket.code.id
  key         = "agent-${filemd5(var.agent_zip)}.zip"
  source      = var.agent_zip
  source_hash = filemd5(var.agent_zip)
}

resource "aws_iam_role" "agent" {
  name = "incimesh-agent"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account }
        ArnLike      = { "aws:SourceArn" = "${local.arn}:*" }
      }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "agent_runtime" {
  role       = aws_iam_role.agent.name
  policy_arn = aws_iam_policy.runtime.arn
}

resource "aws_iam_role_policy" "agent" {
  role = aws_iam_role.agent.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams", "logs:DescribeLogGroups"]
        Resource = "arn:aws:logs:${var.region}:${local.account}:log-group:*"
      },
      { Effect = "Allow", Action = "s3:GetObject", Resource = "${aws_s3_bucket.code.arn}/*" },
    ]
  })
}

locals {
  # What the agent and the Lambdas share; the Lambdas add the intake URL and their identity.
  environment = merge(var.settings, {
    INCIMESH_PROFILE                = "aws"
    INCIMESH_SOURCES                = "config/aws/sources.yaml"
    INCIMESH_SCENARIOS              = "scenarios"
    INCIMESH_AUTH                   = "oidc"
    INCIMESH_OIDC_ISSUER            = local.data.oidc_issuer
    INCIMESH_OIDC_CLIENT_ID         = local.data.client_id
    INCIMESH_AWS_REGION             = var.region
    INCIMESH_AWS_TABLE              = local.data.table
    INCIMESH_AWS_SIM_TABLE          = local.data.sim_table
    INCIMESH_AWS_CHECKPOINT_TABLE   = local.data.checkpoint_table
    INCIMESH_AWS_BUCKET             = local.data.bucket
    INCIMESH_AWS_VECTOR_BUCKET      = local.data.vector_bucket
    INCIMESH_AWS_VECTOR_INDEX       = local.data.vector_index
    INCIMESH_AWS_JOBS_QUEUE_URL     = aws_sqs_queue.jobs.url
    INCIMESH_AWS_JOBS_QUEUE_ARN     = aws_sqs_queue.jobs.arn
    INCIMESH_AWS_SCHEDULE_GROUP     = aws_scheduler_schedule_group.jobs.name
    INCIMESH_AWS_SCHEDULER_ROLE_ARN = aws_iam_role.scheduler.arn
    INCIMESH_AWS_KEY_PROVIDER       = aws_bedrockagentcore_api_key_credential_provider.openrouter.name
    INCIMESH_AWS_SSM_PREFIX         = local.data.ssm_prefix
  }, var.slack_channel == "" ? {} : { INCIMESH_SLACK_CHANNEL = var.slack_channel })
}

resource "aws_bedrockagentcore_agent_runtime" "agent" {
  agent_runtime_name = "incimesh_agent"
  role_arn           = aws_iam_role.agent.arn
  agent_runtime_artifact {
    code_configuration {
      entry_point = ["main.py"]
      runtime     = "PYTHON_3_12"
      code {
        s3 {
          bucket = aws_s3_bucket.code.id
          prefix = aws_s3_object.agent.key
        }
      }
    }
  }
  network_configuration {
    network_mode = "PUBLIC"
  }
  lifecycle_configuration {
    idle_runtime_session_timeout = 900
    max_lifetime                 = 28800
  }
  environment_variables = local.environment
  depends_on            = [aws_iam_role_policy.agent, aws_iam_role_policy_attachment.agent_runtime]
}

output "runtime_arn" {
  value = aws_bedrockagentcore_agent_runtime.agent.agent_runtime_arn
}
output "runtime_policy_arn" {
  value = aws_iam_policy.runtime.arn
}
output "code_bucket" {
  value = aws_s3_bucket.code.id
}
output "jobs_queue_arn" {
  value = aws_sqs_queue.jobs.arn
}
output "jobs_dead_queue_arn" {
  value = aws_sqs_queue.jobs_dead.arn
}
output "workload_name" {
  value = aws_bedrockagentcore_workload_identity.lambdas.name
}
output "environment" {
  value = local.environment
}
