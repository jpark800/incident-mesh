# The front door, kept by `make pause` and `make down` so its addresses never change (#152): the
# HTTP API itself, which the web stack's routes and Lambdas attach to, and the dashboard on S3 and
# CloudFront (#142). The Slack app's request URL and the public link stay the same through any
# rebuild of the other stacks. It reads no other stack, so the data stack can go while it stays.
# While idle it bills only for the dashboard's files in S3.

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
    tags = { project = "incimesh", stack = "edge" }
  }
}

variable "region" {
  type = string
}

# The HTTP API, with no routes of its own: the web stack adds them. The app checks sign-in itself
# (#119), so the API has no authorizer. While the web stack is down, API Gateway keeps the last
# deployment, since it won't deploy an API with no routes, so /api/* answers 500 until it's back.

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


output "api_url" {
  value = aws_apigatewayv2_api.http.api_endpoint
}

output "api_id" {
  value = aws_apigatewayv2_api.http.id
}

output "api_execution_arn" {
  value = aws_apigatewayv2_api.http.execution_arn
}

output "dashboard_url" {
  value = local.dashboard_url
}

output "dashboard_bucket" {
  value = aws_s3_bucket.dashboard.id
}
