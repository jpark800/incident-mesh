# The plain-code side on Lambda: the HTTP API's routes (dashboard API, decisions, Slack's clicks and
# the intake webhook) on the edge stack's API, the jobs Lambda, the alarms Lambda (CloudWatch
# alarms' intake, through SNS), outbox delivery (DynamoDB stream, EventBridge Pipe, one rule per
# source, the action adapter Lambda), and the dashboard's sign-in client and settings (#142). The
# API and the dashboard themselves are in the edge stack, so their addresses outlive this one (#152).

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
    tags = { project = "incimesh", stack = "web" }
  }
}

variable "region" {
  type = string
}

variable "state_bucket" {
  type = string
}

# The deployed commit and its release tag, which the API's health endpoint reports (#157). Make
# passes them from git.
variable "commit" {
  type    = string
  default = ""
}

variable "release" {
  type    = string
  default = ""
}

variable "sources_file" {
  description = "The AWS profile's sources: one outbox rule per source."
  type        = string
  default     = "../../../config/aws/sources.yaml"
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

data "terraform_remote_state" "edge" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "edge.tfstate"
    region = var.region
  }
}

data "terraform_remote_state" "agent" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "agent.tfstate"
    region = var.region
  }
}

locals {
  data    = data.terraform_remote_state.data.outputs
  agent   = data.terraform_remote_state.agent.outputs
  edge    = data.terraform_remote_state.edge.outputs
  sources = [for source in yamldecode(file(var.sources_file)).sources : source.id]
  environment = merge(local.agent.environment, {
    INCIMESH_AWS_AGENT_RUNTIME_ARN = local.agent.runtime_arn
    INCIMESH_AWS_INTAKE_URL        = "${local.edge.api_url}/api/intake"
    INCIMESH_AWS_WORKLOAD_NAME     = local.agent.workload_name
    # A Lambda reads the secrets once, when it starts: a new version starts them again.
    INCIMESH_SECRETS_VERSION = local.data.slack_secrets_version
    # ID tokens from the admin client, as the deploy check signs in, or the browser's (#142).
    INCIMESH_OIDC_CLIENT_ID = "${local.data.client_id},${aws_cognito_user_pool_client.web.id}"
    # The health page shows how many messages each holds (#145).
    INCIMESH_AWS_DEAD_LETTER_QUEUES = join(",", [for queue in local.dead_letter_queues : queue.url])
  })
  # Every dead-letter queue: the agent stack's, for jobs and timers, and this stack's, for actions
  # and alarm notifications (#145).
  dead_letter_queues = merge(local.agent.dead_letter_queues, {
    for queue in [aws_sqs_queue.actions_dead, aws_sqs_queue.alarms_dead] :
    queue.name => { url = queue.url, arn = queue.arn }
  })
}

# One role and one zip for the four Lambdas.

resource "aws_iam_role" "lambdas" {
  name = "incimesh-lambdas"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy_attachment" "lambdas_runtime" {
  role       = aws_iam_role.lambdas.name
  policy_arn = local.agent.runtime_policy_arn
}

# Writes to its own log groups only. Without logs:CreateLogGroup, an invocation still running
# when Terraform deletes a group can't make it again, without retention, and block the next
# apply (#149).
resource "aws_iam_role_policy" "lambdas_logs" {
  role = aws_iam_role.lambdas.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = [for group in aws_cloudwatch_log_group.lambdas : "${group.arn}:*"]
    }]
  })
}

resource "aws_iam_role_policy" "lambdas" {
  role = aws_iam_role.lambdas.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
        Resource = local.agent.jobs_queue_arn
      },
      {
        Effect = "Allow"
        # The second is needed because the jobs Lambda names a runtime user, which gives the agent
        # a workload token (checked 2026-12-03).
        Action   = ["bedrock-agentcore:InvokeAgentRuntime", "bedrock-agentcore:InvokeAgentRuntimeForUser"]
        Resource = [local.agent.runtime_arn, "${local.agent.runtime_arn}/*"]
      },
      {
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = [aws_sqs_queue.actions_dead.arn, aws_sqs_queue.alarms_dead.arn]
      },
      {
        Effect   = "Allow"
        Action   = "sqs:GetQueueAttributes"
        Resource = [for queue in local.dead_letter_queues : queue.arn]
      },
    ]
  })
}

# The zip moved to the agent stack, which the tools Lambda needs it in (#138). The object stays.
removed {
  from = aws_s3_object.lambda
  lifecycle {
    destroy = false
  }
}

locals {
  # Only the API reports them, so a deploy changes no other function's settings.
  build = { for name, value in { INCIMESH_COMMIT = var.commit, INCIMESH_RELEASE = var.release } :
  name => value if value != "" }
  lambdas = {
    api     = { handler = "incimesh.app.aws.lambdas.api", timeout = 30, memory = 2048 }
    jobs    = { handler = "incimesh.app.aws.lambdas.jobs", timeout = 900, memory = 1024 }
    actions = { handler = "incimesh.app.aws.lambdas.actions", timeout = 60, memory = 1024 }
    alarms  = { handler = "incimesh.app.aws.lambdas.alarms", timeout = 60, memory = 1024 }
  }
}

resource "aws_lambda_function" "all" {
  for_each      = local.lambdas
  function_name = "incimesh-${each.key}"
  role          = aws_iam_role.lambdas.arn
  runtime       = "python3.12"
  architectures = ["arm64"]
  handler       = each.value.handler
  timeout       = each.value.timeout
  memory_size   = each.value.memory
  s3_bucket     = local.agent.code_bucket
  s3_key        = local.agent.lambda_key
  environment {
    variables = each.key == "api" ? merge(local.environment, local.build) : local.environment
  }
  depends_on = [aws_iam_role_policy.lambdas_logs, aws_cloudwatch_log_group.lambdas]
}

resource "aws_cloudwatch_log_group" "lambdas" {
  for_each          = local.lambdas
  name              = "/aws/lambda/incimesh-${each.key}"
  retention_in_days = 14
}

# The API's one route, on the edge stack's HTTP API (#152).

resource "aws_apigatewayv2_integration" "api" {
  api_id                 = local.edge.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.all["api"].invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "api" {
  api_id    = local.edge.api_id
  route_key = "ANY /api/{proxy+}"
  target    = "integrations/${aws_apigatewayv2_integration.api.id}"
}

resource "aws_lambda_permission" "api" {
  statement_id  = "api-gateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.all["api"].function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${local.edge.api_execution_arn}/*/*"
}

# Jobs: one message per invocation, so one job's failure retries only that job.

resource "aws_lambda_event_source_mapping" "jobs" {
  event_source_arn = local.agent.jobs_queue_arn
  function_name    = aws_lambda_function.all["jobs"].arn
  batch_size       = 1
}

# CloudWatch alarms: their topic invokes the alarms Lambda with each state change (#134).

resource "aws_sns_topic_subscription" "alarms" {
  topic_arn = local.agent.alarms_topic_arn
  protocol  = "lambda"
  endpoint  = aws_lambda_function.all["alarms"].arn
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.alarms_dead.arn
  })
}

# Alarm notifications that never became alerts (#145). SNS sends here what it couldn't hand to the
# alarms Lambda, and Lambda what failed on every try. The queue must be standard, in the topic's
# account and region (checked 2026-12-04).

resource "aws_sqs_queue" "alarms_dead" {
  name                      = "incimesh-alarms-dead"
  message_retention_seconds = 1209600
}

resource "aws_sqs_queue_policy" "alarms_dead" {
  queue_url = aws_sqs_queue.alarms_dead.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sqs:SendMessage"
      Principal = { Service = "sns.amazonaws.com" }
      Resource  = aws_sqs_queue.alarms_dead.arn
      Condition = { ArnEquals = { "aws:SourceArn" = local.agent.alarms_topic_arn } }
    }]
  })
}

resource "aws_lambda_function_event_invoke_config" "alarms" {
  function_name          = aws_lambda_function.all["alarms"].function_name
  maximum_retry_attempts = 2
  destination_config {
    on_failure {
      destination = aws_sqs_queue.alarms_dead.arn
    }
  }
}

resource "aws_lambda_permission" "alarms" {
  statement_id  = "alarms-topic"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.all["alarms"].function_name
  principal     = "sns.amazonaws.com"
  source_arn    = local.agent.alarms_topic_arn
}

# Outbox delivery: each new outbox item goes from the table's stream through the Pipe to the bus,
# and one rule per source sends it to the action adapter, with retries and a dead-letter queue.

resource "aws_cloudwatch_event_bus" "outbox" {
  name = "incimesh-outbox"
}

resource "aws_iam_role" "pipe" {
  name = "incimesh-outbox-pipe"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "pipes.amazonaws.com" }
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.me.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "pipe" {
  role = aws_iam_role.pipe.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:DescribeStream", "dynamodb:GetRecords", "dynamodb:GetShardIterator", "dynamodb:ListStreams"]
        Resource = local.data.stream_arn
      },
      { Effect = "Allow", Action = "events:PutEvents", Resource = aws_cloudwatch_event_bus.outbox.arn },
    ]
  })
}

resource "aws_pipes_pipe" "outbox" {
  name     = "incimesh-outbox"
  role_arn = aws_iam_role.pipe.arn
  source   = local.data.stream_arn
  target   = aws_cloudwatch_event_bus.outbox.arn

  source_parameters {
    dynamodb_stream_parameters {
      starting_position = "LATEST"
      batch_size        = 1
    }
    filter_criteria {
      filter {
        pattern = jsonencode({
          eventName = ["INSERT"]
          dynamodb  = { NewImage = { pk = { S = ["outbox"] } } }
        })
      }
    }
  }

  target_parameters {
    eventbridge_event_bus_parameters {
      source      = "incimesh.outbox"
      detail_type = "AlertAction"
    }
  }

  depends_on = [aws_iam_role_policy.pipe]
}

resource "aws_sqs_queue" "actions_dead" {
  name                      = "incimesh-actions-dead"
  message_retention_seconds = 1209600
}

resource "aws_sqs_queue_policy" "actions_dead" {
  queue_url = aws_sqs_queue.actions_dead.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sqs:SendMessage"
      Principal = { Service = "events.amazonaws.com" }
      Resource  = aws_sqs_queue.actions_dead.arn
      Condition = { ArnLike = { "aws:SourceArn" = "arn:aws:events:${var.region}:${data.aws_caller_identity.me.account_id}:rule/${aws_cloudwatch_event_bus.outbox.name}/*" } }
    }]
  })
}

resource "aws_cloudwatch_event_rule" "source" {
  for_each       = toset(local.sources)
  name           = "incimesh-outbox-${each.key}"
  event_bus_name = aws_cloudwatch_event_bus.outbox.name
  event_pattern = jsonencode({
    source = ["incimesh.outbox"]
    detail = { dynamodb = { NewImage = { source = { S = [each.key] } } } }
  })
}

resource "aws_cloudwatch_event_target" "source" {
  for_each       = toset(local.sources)
  rule           = aws_cloudwatch_event_rule.source[each.key].name
  event_bus_name = aws_cloudwatch_event_bus.outbox.name
  arn            = aws_lambda_function.all["actions"].arn
  retry_policy {
    maximum_retry_attempts       = 8
    maximum_event_age_in_seconds = 3600
  }
  dead_letter_config {
    arn = aws_sqs_queue.actions_dead.arn
  }
}

# EventBridge invokes the adapter asynchronously: its dead-letter queue catches actions it couldn't
# hand over, and this one catches those whose adapter failed on every try.
resource "aws_lambda_function_event_invoke_config" "actions" {
  function_name          = aws_lambda_function.all["actions"].function_name
  maximum_retry_attempts = 2
  destination_config {
    on_failure {
      destination = aws_sqs_queue.actions_dead.arn
    }
  }
}

resource "aws_lambda_permission" "actions" {
  for_each      = toset(local.sources)
  statement_id  = "outbox-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.all["actions"].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.source[each.key].arn
}

output "dead_letter_queues" {
  description = "Every dead-letter queue, by name: URL and ARN (#145)."
  value       = local.dead_letter_queues
}

# The edge stack's addresses, passed on for demo-env and the Make targets.
output "api_url" {
  value = local.edge.api_url
}

# The browser's own app client (#142): sign-in through managed login, with the authorization code
# and PKCE, back to the dashboard. The data stack's client stays for admin sign-in, as the deploy
# check uses; the API accepts ID tokens for either.
resource "aws_cognito_user_pool_client" "web" {
  name                                 = "dashboard-web"
  user_pool_id                         = local.data.user_pool_id
  generate_secret                      = false
  prevent_user_existence_errors        = "ENABLED"
  explicit_auth_flows                  = ["ALLOW_USER_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email", "profile"]
  callback_urls                        = ["${local.edge.dashboard_url}/auth/callback"]
  logout_urls                          = ["${local.edge.dashboard_url}/"]
  supported_identity_providers         = local.data.identity_providers
  id_token_validity                    = 60
  access_token_validity                = 60
  refresh_token_validity               = 30
  auth_session_validity                = 15
  token_validity_units {
    id_token      = "minutes"
    access_token  = "minutes"
    refresh_token = "days"
  }
}

resource "aws_cognito_managed_login_branding" "web" {
  client_id                   = aws_cognito_user_pool_client.web.id
  user_pool_id                = local.data.user_pool_id
  use_cognito_provided_values = true
}

# What the dashboard reads when it starts: where to sign in. Locally there is no such file, and
# auth is off. It goes into the edge stack's bucket, and with this stack.
resource "aws_s3_object" "dashboard_config" {
  bucket        = local.edge.dashboard_bucket
  key           = "config.json"
  content_type  = "application/json"
  cache_control = "no-cache"
  content = jsonencode({
    auth = { authority = local.data.oidc_issuer, client_id = aws_cognito_user_pool_client.web.id }
  })
}

output "dashboard_url" {
  value = local.edge.dashboard_url
}
