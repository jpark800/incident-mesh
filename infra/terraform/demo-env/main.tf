# The demo environment (#134): the demo service, `checkout`, on Lambda with its `live` alias, its
# feature flags in SSM, its traffic generator, and the CloudWatch alarms on its metrics, which notify
# the agent stack's SNS topic; and the simulated legacy monitor, on a Lambda of its own (#140).
# Destroying it, as `make pause` does, removes every alarm, the only thing here billed by the hour,
# and turns off the scenario launcher, which reads the environment parameter written here.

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
    tags = { project = "incimesh", stack = "demo-env" }
  }
}

variable "region" {
  type = string
}

variable "state_bucket" {
  type = string
}

variable "demo_zip" {
  type    = string
  default = "../../../dist/demo.zip"
}

variable "traffic_minutes" {
  description = "How long the traffic generator runs after a launch."
  type        = number
  default     = 30
}

variable "sources_file" {
  type    = string
  default = "../../../config/aws/sources.yaml"
}

variable "alarms" {
  description = "An alarm per metric the scenarios alert on, at their thresholds."
  type        = map(number)
  default = {
    error_rate  = 0.05
    latency_p99 = 1500
  }
}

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

data "terraform_remote_state" "web" {
  backend = "s3"
  config = {
    bucket = var.state_bucket
    key    = "web.tfstate"
    region = var.region
  }
}

data "aws_caller_identity" "me" {}

locals {
  account   = data.aws_caller_identity.me.account_id
  data      = data.terraform_remote_state.data.outputs
  agent     = data.terraform_remote_state.agent.outputs
  web       = data.terraform_remote_state.web.outputs
  service   = "checkout"
  namespace = "IncidentMesh/Demo"
  play_key  = "demo/${local.service}.json"
}

# The demo service. Launching a scenario changes its environment's VERSION and publishes versions,
# and rollbacks move its alias, so Terraform leaves both alone once made.

resource "aws_iam_role" "checkout" {
  name = "incimesh-demo-checkout"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

# Writes to its own log groups only. Without logs:CreateLogGroup, an invocation still running
# when Terraform deletes a group can't make it again, without retention, and block the next
# apply (#149).
resource "aws_iam_role_policy" "checkout_logs" {
  role = aws_iam_role.checkout.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = ["${aws_cloudwatch_log_group.checkout.arn}:*"]
    }]
  })
}

resource "aws_iam_role_policy" "checkout" {
  role = aws_iam_role.checkout.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = "s3:GetObject", Resource = "${local.data.bucket_arn}/${local.play_key}" },
      { Effect = "Allow", Action = "s3:ListBucket", Resource = local.data.bucket_arn },
      { Effect = "Allow", Action = "ssm:GetParameter", Resource = aws_ssm_parameter.flags.arn },
      { Effect = "Allow", Action = "lambda:GetFunctionConcurrency", Resource = "arn:aws:lambda:${var.region}:${local.account}:function:incimesh-${local.service}" },
    ]
  })
}

resource "aws_cloudwatch_log_group" "checkout" {
  name              = "/aws/lambda/incimesh-${local.service}"
  retention_in_days = 14
}

resource "aws_lambda_function" "checkout" {
  function_name    = "incimesh-${local.service}"
  role             = aws_iam_role.checkout.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "checkout.handler"
  filename         = var.demo_zip
  source_code_hash = filebase64sha256(var.demo_zip)
  memory_size      = 128
  timeout          = 10
  publish          = true
  environment {
    variables = {
      VERSION         = "v0"
      PLAY_BUCKET     = local.data.bucket
      PLAY_KEY        = local.play_key
      FLAGS_PARAMETER = aws_ssm_parameter.flags.name
      ENVIRONMENT_ID  = random_id.environment.hex
    }
  }
  lifecycle {
    ignore_changes = [environment]
  }
  depends_on = [aws_cloudwatch_log_group.checkout, aws_iam_role_policy.checkout_logs]
}

resource "aws_lambda_alias" "live" {
  name             = "live"
  function_name    = aws_lambda_function.checkout.function_name
  function_version = aws_lambda_function.checkout.version
  lifecycle {
    ignore_changes = [function_version]
  }
}

resource "aws_ssm_parameter" "flags" {
  name  = "${local.data.ssm_prefix}/demo/${local.service}/flags"
  type  = "String"
  value = "{}"
  lifecycle {
    ignore_changes = [value]
  }
}

# The traffic generator, which a launch's schedule invokes each minute.

resource "aws_iam_role" "traffic" {
  name = "incimesh-demo-traffic-function"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

# Writes to its own log groups only. Without logs:CreateLogGroup, an invocation still running
# when Terraform deletes a group can't make it again, without retention, and block the next
# apply (#149).
resource "aws_iam_role_policy" "traffic_logs" {
  role = aws_iam_role.traffic.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = ["${aws_cloudwatch_log_group.traffic.arn}:*"]
    }]
  })
}

resource "aws_iam_role_policy" "traffic" {
  role = aws_iam_role.traffic.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_alias.live.arn }]
  })
}

resource "aws_cloudwatch_log_group" "traffic" {
  name              = "/aws/lambda/incimesh-traffic"
  retention_in_days = 14
}

resource "aws_lambda_function" "traffic" {
  function_name    = "incimesh-traffic"
  role             = aws_iam_role.traffic.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "traffic.handler"
  filename         = var.demo_zip
  source_code_hash = filebase64sha256(var.demo_zip)
  memory_size      = 128
  timeout          = 70
  environment {
    variables = {
      CHECKOUT_FUNCTION = aws_lambda_function.checkout.function_name
      CHECKOUT_ALIAS    = aws_lambda_alias.live.name
    }
  }
  depends_on = [aws_cloudwatch_log_group.traffic, aws_iam_role_policy.traffic_logs]
}

# The role EventBridge Scheduler invokes the traffic generator with. The agent stack's policy lets
# the IncidentMesh processes pass it, by this name.
resource "aws_iam_role" "traffic_scheduler" {
  name = "incimesh-demo-traffic"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "traffic_scheduler" {
  role = aws_iam_role.traffic_scheduler.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = aws_lambda_function.traffic.arn }]
  })
}

# The alarms: high resolution, on the service's metrics as it reports them (#134). A launch sets
# one to ALARM; it returns to OK once the fix shows in the metric. Missing data keeps its state.
# They watch the series this environment's service reports under its own ID (#150): an alarm with
# no data looks back past its period, so on the plain series a new one could fire on the last
# environment's final requests.

resource "random_id" "environment" {
  byte_length = 4
}

resource "aws_cloudwatch_metric_alarm" "service" {
  for_each            = var.alarms
  alarm_name          = "incimesh-${local.service}-${each.key}"
  namespace           = local.namespace
  metric_name         = each.key
  dimensions          = { Service = local.service, Environment = random_id.environment.hex }
  statistic           = "Average"
  period              = 10
  evaluation_periods  = 1
  threshold           = each.value
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "ignore"
  alarm_actions       = [local.agent.alarms_topic_arn]
  ok_actions          = [local.agent.alarms_topic_arn]
}

# IncidentMesh's own alarm: a message in any dead-letter queue (#145). It is here, not with the
# queues, so `make pause` removes it with the service's alarms. SQS stops sending an idle queue's
# metrics, so missing data counts as empty.

resource "aws_cloudwatch_metric_alarm" "dead_letters" {
  alarm_name          = "incimesh-dead-letters"
  alarm_description   = "A job, alarm notification or action failed on every try. The health page shows which queue holds it."
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [local.data.ops_topic_arn]
  ok_actions          = [local.data.ops_topic_arn]

  metric_query {
    id          = "total"
    expression  = "SUM(METRICS())"
    label       = "Messages in the dead-letter queues"
    return_data = true
  }

  dynamic "metric_query" {
    for_each = keys(local.web.dead_letter_queues)
    content {
      id = "q${metric_query.key}"
      metric {
        namespace   = "AWS/SQS"
        metric_name = "ApproximateNumberOfMessagesVisible"
        dimensions  = { QueueName = metric_query.value }
        period      = 300
        stat        = "Maximum"
      }
    }
  }
}

# The simulated legacy monitor (#140): a monitoring system outside IncidentMesh, with its own table,
# its own webhook to IncidentMesh's intake and its own API key. Its function URL is public: anyone
# may read its status page, and the API needs the key.

locals {
  monitor_source = one([for source in yamldecode(file(var.sources_file)).sources : source.id if source.type == "sim_legacy_monitor_api"])
}

resource "aws_dynamodb_table" "monitor" {
  name         = "incimesh-legacy-monitor"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"
  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
}

ephemeral "random_password" "monitor_key" {
  length  = 40
  special = false
}

resource "aws_ssm_parameter" "monitor_key" {
  name             = "${local.data.ssm_prefix}/demo/legacy-monitor-key"
  type             = "SecureString"
  value_wo         = ephemeral.random_password.monitor_key.result
  value_wo_version = 1
}

resource "aws_iam_role" "monitor" {
  name = "incimesh-legacy-monitor"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "lambda.amazonaws.com" } }]
  })
}

# Writes to its own log groups only. Without logs:CreateLogGroup, an invocation still running
# when Terraform deletes a group can't make it again, without retention, and block the next
# apply (#149).
resource "aws_iam_role_policy" "monitor_logs" {
  role = aws_iam_role.monitor.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = ["${aws_cloudwatch_log_group.monitor.arn}:*"]
    }]
  })
}

resource "aws_iam_role_policy" "monitor" {
  role = aws_iam_role.monitor.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:Scan", "dynamodb:ConditionCheckItem"]
        Resource = aws_dynamodb_table.monitor.arn
      },
      {
        Effect = "Allow"
        Action = "ssm:GetParameter"
        Resource = [
          aws_ssm_parameter.monitor_key.arn,
          "arn:aws:ssm:${var.region}:${local.account}:parameter${local.data.ssm_prefix}/intake-token",
        ]
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "monitor" {
  name              = "/aws/lambda/incimesh-legacy-monitor"
  retention_in_days = 14
}

resource "aws_lambda_function" "monitor" {
  function_name    = "incimesh-legacy-monitor"
  role             = aws_iam_role.monitor.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "legacy_monitor.handler"
  filename         = var.demo_zip
  source_code_hash = filebase64sha256(var.demo_zip)
  memory_size      = 128
  timeout          = 30
  environment {
    variables = {
      TABLE                   = aws_dynamodb_table.monitor.name
      KEY_PARAMETER           = aws_ssm_parameter.monitor_key.name
      WEBHOOK_URL             = "${local.web.api_url}/api/intake/${local.monitor_source}"
      WEBHOOK_TOKEN_PARAMETER = "${local.data.ssm_prefix}/intake-token"
    }
  }
  depends_on = [aws_cloudwatch_log_group.monitor, aws_iam_role_policy.monitor_logs]
}

resource "aws_lambda_function_url" "monitor" {
  function_name      = aws_lambda_function.monitor.function_name
  authorization_type = "NONE"
}

# A public function URL needs both permissions; the second applies only through the URL.
resource "aws_lambda_permission" "monitor_url" {
  statement_id           = "public-function-url"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.monitor.function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "monitor_invoke" {
  statement_id             = "public-function-url-invoke"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.monitor.function_name
  principal                = "*"
  invoked_via_function_url = true
}

# What the IncidentMesh processes read to act on the demo environment. Destroying this stack deletes
# it, and with it gone, scenarios don't launch.
resource "aws_ssm_parameter" "environment" {
  name = "${local.data.ssm_prefix}/demo/environment"
  type = "String"
  value = jsonencode({
    service              = local.service
    function             = aws_lambda_function.checkout.function_name
    alias                = aws_lambda_alias.live.name
    flags_parameter      = aws_ssm_parameter.flags.name
    log_group            = aws_cloudwatch_log_group.checkout.name
    namespace            = local.namespace
    play_bucket          = local.data.bucket
    play_key             = local.play_key
    traffic_function_arn = aws_lambda_function.traffic.arn
    traffic_role_arn     = aws_iam_role.traffic_scheduler.arn
    traffic_minutes      = var.traffic_minutes
    # The function URL ends with a slash; the monitor's links don't.
    legacy_monitor_url           = trimsuffix(aws_lambda_function_url.monitor.function_url, "/")
    legacy_monitor_key_parameter = aws_ssm_parameter.monitor_key.name
  })
}

output "checkout_function" {
  value = aws_lambda_function.checkout.function_name
}
output "legacy_monitor_url" {
  value = aws_lambda_function_url.monitor.function_url
}
output "alarms" {
  value = [for alarm in aws_cloudwatch_metric_alarm.service : alarm.alarm_name]
}
