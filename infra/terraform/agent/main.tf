# The agent on AgentCore Runtime, deployed as a zip (#116), with the OpenRouter key in AgentCore
# Identity (#120), and what it shares with the Lambdas: the jobs queue, the schedule group, and
# the policy that lets a process use the data stack and the demo service (#134), the SNS topic
# the demo service's alarms notify, and the tools through AgentCore Gateway: the Gateway, one target
# per source namespace, and the tools Lambda behind them (#138). It also uploads the Lambdas' zip,
# which the web stack's Lambdas share. AgentCore Policy checks each tool call at the Gateway (#139).

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws  = { source = "hashicorp/aws", version = "~> 6.75" }
    time = { source = "hashicorp/time", version = "~> 0.13" }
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

variable "lambda_zip" {
  type    = string
  default = "../../../dist/lambda.zip"
}

variable "gateway" {
  description = "The Gateway's targets and tools, and the Cedar policies, from infra/gateway_tools.py."
  type        = string
  default     = "../../../dist/gateway.json"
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

variable "launches_per_person" {
  description = "Scenarios one person can launch in a UTC day; the admin group has no such limit (#143)."
  type        = number
  default     = 10
}

variable "launches_per_day" {
  description = "Scenarios everyone together can launch in a UTC day (#143)."
  type        = number
  default     = 50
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
  # Names the demo-env stack gives what it makes, so this policy can name them first (#134).
  demo = {
    function  = "arn:aws:lambda:${var.region}:${local.account}:function:incimesh-checkout"
    traffic   = "arn:aws:lambda:${var.region}:${local.account}:function:incimesh-traffic"
    log_group = "arn:aws:logs:${var.region}:${local.account}:log-group:/aws/lambda/incimesh-checkout"
    alarms    = "arn:aws:cloudwatch:${var.region}:${local.account}:alarm:incimesh-*"
    role      = "arn:aws:iam::${local.account}:role/incimesh-demo-traffic"
    namespace = "IncidentMesh/Demo"
    parameter = "${local.data.ssm_prefix}/demo/environment"
  }
}

# The CloudWatch source's topic: the demo service's alarms notify it, and it invokes the alarms
# Lambda in the web stack.

resource "aws_sns_topic" "alarms" {
  name = "incimesh-alarms"
}

resource "aws_sns_topic_policy" "alarms" {
  arn = aws_sns_topic.alarms.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sns:Publish"
      Principal = { Service = "cloudwatch.amazonaws.com" }
      Resource  = aws_sns_topic.alarms.arn
      Condition = { StringEquals = { "aws:SourceAccount" = local.account } }
    }]
  })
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

# Deduplicated by content: EventBridge Scheduler can't give a message a deduplication ID, and
# without one SQS refuses it, so no timer or later scenario alert ran (#141).
resource "aws_sqs_queue" "jobs" {
  name                        = "incimesh-jobs.fifo"
  fifo_queue                  = true
  content_based_deduplication = true
  visibility_timeout_seconds  = 960
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.jobs_dead.arn
    maxReceiveCount     = 3
  })
}

# Timers and later scenario alerts: one-time schedules that send a job to the queue. A due job
# Scheduler couldn't send goes to a dead-letter queue, which must be a standard queue (checked
# 2026-12-04) (#145).

resource "aws_sqs_queue" "timers_dead" {
  name                      = "incimesh-timers-dead"
  message_retention_seconds = 1209600
}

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
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "sqs:SendMessage"
      Resource = [aws_sqs_queue.jobs.arn, aws_sqs_queue.timers_dead.arn]
    }]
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
      # The tools: the agent calls them, and the API reads the alerting metrics through them.
      { Effect = "Allow", Action = "bedrock-agentcore:InvokeGateway", Resource = "${local.arn}:gateway/incimesh-*" },
      # The demo service: launching scenarios on it, and the tools that read and change it.
      {
        Effect = "Allow"
        Action = [
          "lambda:GetFunctionConfiguration", "lambda:UpdateFunctionConfiguration",
          "lambda:PublishVersion", "lambda:ListVersionsByFunction", "lambda:GetAlias",
          "lambda:UpdateAlias", "lambda:PutFunctionConcurrency", "lambda:DeleteFunctionConcurrency",
          "lambda:GetFunctionConcurrency", "lambda:GetFunction",
        ]
        Resource = [local.demo.function, "${local.demo.function}:*"]
      },
      { Effect = "Allow", Action = "lambda:InvokeFunction", Resource = local.demo.traffic },
      { Effect = "Allow", Action = "iam:PassRole", Resource = local.demo.role },
      {
        Effect   = "Allow"
        Action   = ["ssm:GetParameter", "ssm:PutParameter"]
        Resource = "arn:aws:ssm:${var.region}:${local.account}:parameter${local.data.ssm_prefix}/demo/*"
      },
      {
        Effect    = "Allow"
        Action    = "cloudwatch:PutMetricData"
        Resource  = "*"
        Condition = { StringEquals = { "cloudwatch:namespace" = local.demo.namespace } }
      },
      { Effect = "Allow", Action = "cloudwatch:GetMetricData", Resource = "*" },
      {
        Effect   = "Allow"
        Action   = ["cloudwatch:SetAlarmState", "cloudwatch:DisableAlarmActions", "cloudwatch:EnableAlarmActions", "cloudwatch:DescribeAlarms"]
        Resource = local.demo.alarms
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:FilterLogEvents"]
        Resource = [local.demo.log_group, "${local.demo.log_group}:*"]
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
  # What the agent and the Lambdas share; the Lambdas add the intake URL and their identity. The
  # tools Lambda gets it without the Gateway's address, which it doesn't call.
  environment = merge(local.base_environment, {
    INCIMESH_AWS_GATEWAY_URL = aws_bedrockagentcore_gateway.tools.gateway_url
  })
  base_environment = merge(var.settings, {
    INCIMESH_PROFILE                    = "aws"
    INCIMESH_SOURCES                    = "config/aws/sources.yaml"
    INCIMESH_SCENARIOS                  = "scenarios"
    INCIMESH_AUTH                       = "oidc"
    INCIMESH_OIDC_ISSUER                = local.data.oidc_issuer
    INCIMESH_OIDC_CLIENT_ID             = local.data.client_id
    INCIMESH_AWS_REGION                 = var.region
    INCIMESH_AWS_TABLE                  = local.data.table
    INCIMESH_AWS_SIM_TABLE              = local.data.sim_table
    INCIMESH_AWS_CHECKPOINT_TABLE       = local.data.checkpoint_table
    INCIMESH_AWS_BUCKET                 = local.data.bucket
    INCIMESH_AWS_VECTOR_BUCKET          = local.data.vector_bucket
    INCIMESH_AWS_VECTOR_INDEX           = local.data.vector_index
    INCIMESH_AWS_JOBS_QUEUE_URL         = aws_sqs_queue.jobs.url
    INCIMESH_AWS_JOBS_QUEUE_ARN         = aws_sqs_queue.jobs.arn
    INCIMESH_AWS_SCHEDULE_GROUP         = aws_scheduler_schedule_group.jobs.name
    INCIMESH_AWS_SCHEDULER_ROLE_ARN     = aws_iam_role.scheduler.arn
    INCIMESH_AWS_TIMERS_DEAD_LETTER_ARN = aws_sqs_queue.timers_dead.arn
    INCIMESH_AWS_KEY_PROVIDER           = aws_bedrockagentcore_api_key_credential_provider.openrouter.name
    INCIMESH_AWS_SSM_PREFIX             = local.data.ssm_prefix
    INCIMESH_AWS_DEMO_PARAMETER         = local.demo.parameter
    # The tools read one-minute averages: the latest is all after the fix after 130 s (#137).
    INCIMESH_VERIFY_DELAY = "130"
    # The cost controls' daily launch limits (#143).
    INCIMESH_LAUNCHES_PER_PERSON = tostring(var.launches_per_person)
    INCIMESH_LAUNCHES_PER_DAY    = tostring(var.launches_per_day)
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

# The runtime's log group. AgentCore Runtime makes it itself, a second after the runtime (checked
# 2026-12-05), and its name holds the runtime's ID, so Terraform can neither make it first nor
# import it on a fresh deploy. This adopts it: it sets the group's retention once the group exists,
# and deletes the group when the runtime goes, so `make down` leaves no logs behind (#148).
resource "terraform_data" "agent_logs" {
  input = {
    group  = "/aws/bedrock-agentcore/runtimes/${aws_bedrockagentcore_agent_runtime.agent.agent_runtime_id}-DEFAULT"
    region = var.region
  }

  provisioner "local-exec" {
    command = <<-EOT
      for try in $(seq 1 30); do
        aws logs put-retention-policy --region ${self.input.region} \
          --log-group-name '${self.input.group}' --retention-in-days 14 && exit 0
        sleep 2
      done
      exit 1
    EOT
  }

  # Succeeds once the group is gone, whether this deleted it or it was already gone.
  provisioner "local-exec" {
    when    = destroy
    command = <<-EOT
      aws logs delete-log-group --region ${self.input.region} --log-group-name '${self.input.group}' \
        || test "$(aws logs describe-log-groups --region ${self.input.region} \
          --log-group-name-prefix '${self.input.group}' --query 'length(logGroups)' --output text)" = 0
    EOT
  }
}

# The Lambdas' zip: the tools Lambda here, and the web stack's Lambdas.
resource "aws_s3_object" "lambda" {
  bucket      = aws_s3_bucket.code.id
  key         = "lambda-${filemd5(var.lambda_zip)}.zip"
  source      = var.lambda_zip
  source_hash = filemd5(var.lambda_zip)
}

# The tools through AgentCore Gateway (#138). The Gateway checks each caller's IAM identity and calls
# the tools Lambda with its own role. Each source namespace is a target, so the agent sees
# `<namespace>___<tool>`.

resource "aws_iam_role" "tools" {
  name = "incimesh-tools"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy_attachment" "tools_runtime" {
  role       = aws_iam_role.tools.name
  policy_arn = aws_iam_policy.runtime.arn
}

# Writes to its own log groups only. Without logs:CreateLogGroup, an invocation still running
# when Terraform deletes a group can't make it again, without retention, and block the next
# apply (#149).
resource "aws_iam_role_policy" "tools_logs" {
  role = aws_iam_role.tools.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = ["${aws_cloudwatch_log_group.tools.arn}:*"]
    }]
  })
}

resource "aws_cloudwatch_log_group" "tools" {
  name              = "/aws/lambda/incimesh-tools"
  retention_in_days = 14
}

resource "aws_lambda_function" "tools" {
  function_name = "incimesh-tools"
  role          = aws_iam_role.tools.arn
  runtime       = "python3.12"
  architectures = ["arm64"]
  handler       = "incimesh.app.aws.lambdas.tools"
  timeout       = 120
  memory_size   = 1024
  s3_bucket     = aws_s3_object.lambda.bucket
  s3_key        = aws_s3_object.lambda.key
  environment {
    variables = local.base_environment
  }
  depends_on = [aws_iam_role_policy.tools_logs, aws_cloudwatch_log_group.tools]
}

resource "aws_iam_role" "gateway" {
  name = "incimesh-gateway"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account }
        ArnLike      = { "aws:SourceArn" = "${local.arn}:gateway/*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "gateway" {
  role = aws_iam_role.gateway.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.tools.arn },
      # Without these, AgentCore Policy denies every call (checked 2026-12-04).
      {
        Effect   = "Allow"
        Action   = ["bedrock-agentcore:AuthorizeAction", "bedrock-agentcore:PartiallyAuthorizeActions", "bedrock-agentcore:GetPolicyEngine"]
        Resource = [aws_bedrockagentcore_policy_engine.tools.policy_engine_arn, "${local.arn}:gateway/incimesh-*"]
      },
    ]
  })
}

# The Gateway checks its role may read the policy engine when it is made or changed, so it waits
# until IAM has the role's permissions everywhere (checked 2026-12-04).
resource "time_sleep" "gateway_role" {
  create_duration = "15s"
  triggers        = { policy = aws_iam_role_policy.gateway.policy }
}

resource "aws_bedrockagentcore_gateway" "tools" {
  name            = "incimesh-tools"
  role_arn        = aws_iam_role.gateway.arn
  protocol_type   = "MCP"
  authorizer_type = "AWS_IAM"
  # Without it the Gateway accepts only 2025-03-26, and the MCP client's first try at its own
  # version, the stateless 2026-07-28, fails before it falls back (checked 2026-12-04).
  protocol_configuration {
    mcp {
      supported_versions = ["2026-07-28", "2025-03-26"]
    }
  }
  policy_engine_configuration {
    arn  = aws_bedrockagentcore_policy_engine.tools.policy_engine_arn
    mode = "ENFORCE"
  }
  depends_on = [time_sleep.gateway_role]
}

locals {
  gateway       = jsondecode(file(var.gateway))
  gateway_tools = local.gateway.targets
}

resource "aws_bedrockagentcore_gateway_target" "tools" {
  for_each           = local.gateway_tools
  name               = each.key
  gateway_identifier = aws_bedrockagentcore_gateway.tools.gateway_id
  credential_provider_configuration {
    gateway_iam_role {}
  }
  target_configuration {
    mcp {
      lambda {
        lambda_arn = aws_lambda_function.tools.arn
        tool_schema {
          dynamic "inline_payload" {
            for_each = each.value
            content {
              name        = inline_payload.value.name
              description = inline_payload.value.description
              input_schema {
                type = "object"
                dynamic "property" {
                  for_each = inline_payload.value.inputSchema.properties
                  content {
                    name        = property.key
                    type        = property.value.type
                    description = try(property.value.description, null)
                    required    = contains(inline_payload.value.inputSchema.required, property.key)
                  }
                }
              }
            }
          }
        }
      }
    }
  }
  depends_on = [aws_iam_role_policy.gateway]
}

# AgentCore Policy (#139): Cedar rules the Gateway checks on every call, whatever the caller's code
# does. infra/gateway_tools.py writes them, and tests/test_policy.py checks them with Cedar; this
# fills in the names they need. Anything no rule permits is denied.

locals {
  policy_names = {
    "{{account}}"      = local.account
    "{{gateway_arn}}"  = aws_bedrockagentcore_gateway.tools.gateway_arn
    "{{agent_role}}"   = aws_iam_role.agent.name
    "{{lambdas_role}}" = "incimesh-lambdas"
  }
  policies = {
    for name, statement in local.gateway.policies : name => replace(replace(replace(replace(
      statement,
      "{{account}}", local.policy_names["{{account}}"]),
      "{{gateway_arn}}", local.policy_names["{{gateway_arn}}"]),
      "{{agent_role}}", local.policy_names["{{agent_role}}"]),
    "{{lambdas_role}}", local.policy_names["{{lambdas_role}}"])
  }
}

resource "aws_bedrockagentcore_policy_engine" "tools" {
  name = "incimesh_tools"
}

resource "aws_bedrockagentcore_policy" "tools" {
  for_each         = local.policies
  name             = each.key
  policy_engine_id = aws_bedrockagentcore_policy_engine.tools.policy_engine_id
  definition {
    cedar {
      statement = each.value
    }
  }
  depends_on = [aws_bedrockagentcore_gateway_target.tools]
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
output "lambda_key" {
  value = aws_s3_object.lambda.key
}
output "gateway_url" {
  value = aws_bedrockagentcore_gateway.tools.gateway_url
}
output "jobs_queue_arn" {
  value = aws_sqs_queue.jobs.arn
}
output "jobs_dead_queue_arn" {
  value = aws_sqs_queue.jobs_dead.arn
}
output "dead_letter_queues" {
  description = "The agent stack's dead-letter queues, by name: URL and ARN (#145)."
  value = {
    for queue in [aws_sqs_queue.jobs_dead, aws_sqs_queue.timers_dead] :
    queue.name => { url = queue.url, arn = queue.arn }
  }
}
output "alarms_topic_arn" {
  value = aws_sns_topic.alarms.arn
}
output "schedule_group" {
  value = aws_scheduler_schedule_group.jobs.name
}
output "workload_name" {
  value = aws_bedrockagentcore_workload_identity.lambdas.name
}
output "environment" {
  value = local.environment
}
