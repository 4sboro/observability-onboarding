# Read-only role assumed by onboard in every workload account.
# Apply once per account (or convert to a CloudFormation StackSet if that is how
# you roll out account baselines). It can read tags, stacks and metrics - nothing else.

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

variable "role_name" {
  type    = string
  default = "ObservabilityReadOnly"
}

variable "trusted_principal_arns" {
  description = "Roles in the platform account allowed to assume this role (the onboard runner and CI)."
  type        = list(string)
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = var.trusted_principal_arns
    }
  }
}

data "aws_iam_policy_document" "read" {
  statement {
    sid = "Discovery"
    actions = [
      "tag:GetResources",
      "tag:GetTagKeys",
      "tag:GetTagValues",
      "cloudformation:ListStacks",
      "cloudformation:DescribeStacks",
      "cloudformation:ListStackResources",
      "resource-explorer-2:Search",
      "resource-explorer-2:ListViews",
      "resource-explorer-2:GetView",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "Metrics"
    actions   = ["cloudwatch:ListMetrics", "cloudwatch:GetMetricData", "cloudwatch:DescribeAlarms"]
    resources = ["*"]
  }
}

resource "aws_iam_role" "this" {
  name                 = var.role_name
  assume_role_policy   = data.aws_iam_policy_document.trust.json
  max_session_duration = 3600
  tags = {
    managed_by = "onboard"
    purpose    = "observability-readonly"
  }
}

resource "aws_iam_role_policy" "read" {
  name   = "observability-read"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.read.json
}

output "role_arn" {
  value = aws_iam_role.this.arn
}
