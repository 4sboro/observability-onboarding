# Team root - copied once by `onboard generate`. One Terraform state per team.
# Everything else in this folder (services/*.json, dashboards/*.json) is generated:
# change the catalog and regenerate rather than editing those files.

terraform {
  required_version = ">= 1.5"

  required_providers {
    datadog = {
      source  = "DataDog/datadog"
      version = "~> 3.40"
    }
  }

  # Configure a remote backend before the first apply, e.g.:
  # backend "s3" {
  #   bucket         = "<state-bucket>"
  #   key            = "observability/teams/<team-id>.tfstate"
  #   region         = "us-east-1"
  #   dynamodb_table = "<lock-table>"
  # }
}

# Credentials come from DD_API_KEY and DD_APP_KEY in the CI apply job.
provider "datadog" {
  api_url = var.datadog_api_url
}

variable "datadog_api_url" {
  type    = string
  default = "https://api.us5.datadoghq.com/"
}

variable "datadog_app_url" {
  type    = string
  default = "https://us5.datadoghq.com"
}

locals {
  services = {
    for f in fileset("${path.module}/services", "*.json") :
    trimsuffix(f, ".json") => jsondecode(file("${path.module}/services/${f}"))
  }
  dashboards = {
    for f in fileset("${path.module}/dashboards", "*.json") :
    trimsuffix(f, ".json") => file("${path.module}/dashboards/${f}")
  }
}

resource "datadog_dashboard_json" "layer" {
  for_each  = local.dashboards
  dashboard = each.value
}

module "service" {
  source   = "../../modules/service_monitoring"
  for_each = local.services

  monitors        = each.value.monitors
  dashboard_urls  = { for layer, d in datadog_dashboard_json.layer : layer => d.url }
  datadog_app_url = var.datadog_app_url
}

output "dashboard_urls" {
  value = { for layer, d in datadog_dashboard_json.layer : layer => "${var.datadog_app_url}${d.url}" }
}
