# The plain-code side on Lambda: the HTTP API (dashboard API, decisions, Slack's clicks and the
# intake webhook), the jobs Lambda, the alarms Lambda (CloudWatch alarms' intake, through SNS), and
# outbox delivery (DynamoDB stream, EventBridge Pipe, one rule per source, the action adapter
# Lambda). Phase 6 adds the dashboard on S3 and CloudFront.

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
  sources = [for source in yamldecode(file(var.sources_file)).sources : source.id]
  environment = merge(local.agent.environment, {
    INCIMESH_AWS_AGENT_RUNTIME_ARN = local.agent.runtime_arn
    INCIMESH_AWS_INTAKE_URL        = "${aws_apigatewayv2_api.http.api_endpoint}/api/intake"
    INCIMESH_AWS_WORKLOAD_NAME     = local.agent.workload_name
    # A Lambda reads the secrets once, when it starts: a new version starts them again.
    INCIMESH_SECRETS_VERSION = local.data.slack_secrets_version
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

resource "aws_iam_role_policy_attachment" "lambdas_logs" {
  role       = aws_iam_role.lambdas.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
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
      { Effect = "Allow", Action = "sqs:SendMessage", Resource = aws_sqs_queue.actions_dead.arn },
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
  lambdas = {
    api     = { handler = "incimesh.app.aws.api", timeout = 30, memory = 2048 }
    jobs    = { handler = "incimesh.app.aws.jobs", timeout = 900, memory = 1024 }
    actions = { handler = "incimesh.app.aws.actions", timeout = 60, memory = 1024 }
    alarms  = { handler = "incimesh.app.aws.alarms", timeout = 60, memory = 1024 }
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
    variables = local.environment
  }
  depends_on = [aws_iam_role_policy_attachment.lambdas_logs, aws_cloudwatch_log_group.lambdas]
}

resource "aws_cloudwatch_log_group" "lambdas" {
  for_each          = local.lambdas
  name              = "/aws/lambda/incimesh-${each.key}"
  retention_in_days = 14
}

# The HTTP API. The app checks sign-in itself (#119), so the API has no authorizer.

resource "aws_apigatewayv2_api" "http" {
  name          = "incimesh"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.http.id
  name        = "$default"
  auto_deploy = true
  # One line per request, since the app doesn't log the requests it refuses.
  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.api_access.arn
    format = jsonencode({
      id      = "$context.requestId"
      time    = "$context.requestTime"
      method  = "$context.httpMethod"
      path    = "$context.path"
      status  = "$context.status"
      latency = "$context.responseLatency"
      error   = "$context.integrationErrorMessage"
    })
  }
}

resource "aws_cloudwatch_log_group" "api_access" {
  name              = "/aws/apigateway/incimesh"
  retention_in_days = 14
}

resource "aws_apigatewayv2_integration" "api" {
  api_id                 = aws_apigatewayv2_api.http.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.all["api"].invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "api" {
  api_id    = aws_apigatewayv2_api.http.id
  route_key = "ANY /api/{proxy+}"
  target    = "integrations/${aws_apigatewayv2_integration.api.id}"
}

resource "aws_lambda_permission" "api" {
  statement_id  = "api-gateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.all["api"].function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http.execution_arn}/*/*"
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

output "api_url" {
  value = aws_apigatewayv2_api.http.api_endpoint
}
