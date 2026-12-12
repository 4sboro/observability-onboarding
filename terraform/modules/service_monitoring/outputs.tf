output "monitor_ids" {
  description = "Datadog monitor IDs keyed by onboard monitor key."
  value       = { for k, m in datadog_monitor.this : k => m.id }
}
