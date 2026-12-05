# The plain-code side on Lambda: the HTTP API (dashboard API, decisions, Slack's clicks and the
# intake webhook), the jobs Lambda, the alarms Lambda (CloudWatch alarms' intake, through SNS), and
# outbox delivery (DynamoDB stream, EventBridge Pipe, one rule per source, the action adapter
# Lambda), and the dashboard on S3 and CloudFront with its sign-in client (#142).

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
  depends_on = [aws_iam_role_policy.lambdas_logs, aws_cloudwatch_log_group.lambdas]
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

output "api_url" {
  value = aws_apigatewayv2_api.http.api_endpoint
}

# The dashboard on S3 and CloudFront (#142). CloudFront serves the static build from a private
# bucket, and passes /api/* to the HTTP API, so the dashboard and the API share one origin and
# need no CORS. Paths without a file extension get index.html, for the dashboard's own routes.

variable "dashboard_dir" {
  description = "The dashboard's static build, from `npm run build -w dashboard`."
  type        = string
  default     = "../../../dashboard/dist"
}

resource "aws_s3_bucket" "dashboard" {
  bucket_prefix = "incimesh-dashboard-"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "dashboard" {
  bucket                  = aws_s3_bucket.dashboard.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_cloudfront_origin_access_control" "dashboard" {
  name                              = "incimesh-dashboard"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_s3_bucket_policy" "dashboard" {
  bucket = aws_s3_bucket.dashboard.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "s3:GetObject"
      Principal = { Service = "cloudfront.amazonaws.com" }
      Resource  = "${aws_s3_bucket.dashboard.arn}/*"
      Condition = { StringEquals = { "AWS:SourceArn" = aws_cloudfront_distribution.dashboard.arn } }
    }]
  })
}

resource "aws_cloudfront_function" "routes" {
  name    = "incimesh-dashboard-routes"
  runtime = "cloudfront-js-2.0"
  publish = true
  code    = <<-JS
    function handler(event) {
      var request = event.request;
      if (request.uri.indexOf(".") === -1) {
        request.uri = "/index.html";
      }
      return request;
    }
  JS
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_origin_request_policy" "api" {
  name = "Managed-AllViewerExceptHostHeader"
}

data "aws_cloudfront_response_headers_policy" "security" {
  name = "Managed-SecurityHeadersPolicy"
}

resource "aws_cloudfront_distribution" "dashboard" {
  enabled             = true
  comment             = "IncidentMesh dashboard"
  default_root_object = "index.html"
  price_class         = "PriceClass_100"
  http_version        = "http2and3"

  origin {
    origin_id                = "dashboard"
    domain_name              = aws_s3_bucket.dashboard.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.dashboard.id
  }

  origin {
    origin_id   = "api"
    domain_name = replace(aws_apigatewayv2_api.http.api_endpoint, "https://", "")
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  default_cache_behavior {
    target_origin_id           = "dashboard"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
    response_headers_policy_id = data.aws_cloudfront_response_headers_policy.security.id
    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.routes.arn
    }
  }

  ordered_cache_behavior {
    path_pattern             = "/api/*"
    target_origin_id         = "api"
    viewer_protocol_policy   = "https-only"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    compress                 = true
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.api.id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

locals {
  dashboard_url = "https://${aws_cloudfront_distribution.dashboard.domain_name}"
  content_types = {
    html  = "text/html; charset=utf-8", js = "text/javascript", css = "text/css",
    json  = "application/json", svg = "image/svg+xml", png = "image/png", ico = "image/x-icon",
    woff2 = "font/woff2", txt = "text/plain; charset=utf-8", map = "application/json",
  }
  dashboard_files = fileset(var.dashboard_dir, "**")
}

# The build's files. Names under assets/ carry a hash of their content, so they are cached for a
# year; everything else is checked again on each visit.
resource "aws_s3_object" "dashboard" {
  for_each      = local.dashboard_files
  bucket        = aws_s3_bucket.dashboard.id
  key           = each.value
  source        = "${var.dashboard_dir}/${each.value}"
  etag          = filemd5("${var.dashboard_dir}/${each.value}")
  content_type  = lookup(local.content_types, reverse(split(".", each.value))[0], "application/octet-stream")
  cache_control = startswith(each.value, "assets/") ? "public, max-age=31536000, immutable" : "no-cache"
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
  callback_urls                        = ["${local.dashboard_url}/auth/callback"]
  logout_urls                          = ["${local.dashboard_url}/"]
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
# auth is off.
resource "aws_s3_object" "dashboard_config" {
  bucket        = aws_s3_bucket.dashboard.id
  key           = "config.json"
  content_type  = "application/json"
  cache_control = "no-cache"
  content = jsonencode({
    auth = { authority = local.data.oidc_issuer, client_id = aws_cognito_user_pool_client.web.id }
  })
}

output "dashboard_url" {
  value = local.dashboard_url
}
