# The demo environment (#134): the demo service, `checkout`, on Lambda with its `live` alias, its
# feature flags in SSM, its traffic generator, and the CloudWatch alarms on its metrics, which notify
# the agent stack's SNS topic. Destroying it, as `make pause` does, removes every alarm, the only
# thing here billed by the hour, and turns off the scenario launcher, which reads the environment
# parameter written here.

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

data "aws_caller_identity" "me" {}

locals {
  account   = data.aws_caller_identity.me.account_id
  data      = data.terraform_remote_state.data.outputs
  agent     = data.terraform_remote_state.agent.outputs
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

resource "aws_iam_role_policy_attachment" "checkout_logs" {
  role       = aws_iam_role.checkout.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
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
    }
  }
  lifecycle {
    ignore_changes = [environment]
  }
  depends_on = [aws_cloudwatch_log_group.checkout, aws_iam_role_policy_attachment.checkout_logs]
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

resource "aws_iam_role_policy_attachment" "traffic_logs" {
  role       = aws_iam_role.traffic.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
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
  depends_on = [aws_cloudwatch_log_group.traffic, aws_iam_role_policy_attachment.traffic_logs]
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

resource "aws_cloudwatch_metric_alarm" "service" {
  for_each            = var.alarms
  alarm_name          = "incimesh-${local.service}-${each.key}"
  namespace           = local.namespace
  metric_name         = each.key
  dimensions          = { Service = local.service }
  statistic           = "Average"
  period              = 10
  evaluation_periods  = 1
  threshold           = each.value
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "ignore"
  alarm_actions       = [local.agent.alarms_topic_arn]
  ok_actions          = [local.agent.alarms_topic_arn]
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
  })
}

output "checkout_function" {
  value = aws_lambda_function.checkout.function_name
}
output "alarms" {
  value = [for alarm in aws_cloudwatch_metric_alarm.service : alarm.alarm_name]
}
