locals {
  monitors = { for m in var.monitors : m.key => m }
}

resource "datadog_monitor" "this" {
  for_each = local.monitors

  name     = each.value.name
  type     = "query alert"
  query    = each.value.query
  priority = each.value.priority
  tags     = each.value.tags

  # Alert contract: the generated message carries summary, service, team, env,
  # priority, runbook and the notification handle; the dashboard link is added here.
  message = join("\n", compact([
    each.value.message,
    try("Dashboard: ${var.datadog_app_url}${var.dashboard_urls[each.value.layer]}", ""),
  ]))

  evaluation_delay    = each.value.evaluation_delay
  notify_no_data      = each.value.notify_no_data
  require_full_window = false
  include_tags        = true

  monitor_thresholds {
    critical          = each.value.critical
    critical_recovery = each.value.critical_recovery
  }
}
