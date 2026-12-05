resource "google_monitoring_alert_policy" "shop_errors_counted" {
  display_name = "[P2] Visitors see errors on the shop pages (prod)"
  combiner     = "OR"
  severity     = "ERROR"

  user_labels = {
    priority = "p2"
    tier     = "act-now"
    family   = "shop-errors"
    signal   = "event"
  }

  notification_channels = local.p2_channels

  alert_strategy {
    notification_prompts = ["OPENED"]
    auto_close           = "1800s"
  }

  conditions {
    display_name = "Error count is high"
    condition_threshold {
      filter          = "metric.type=\"logging.googleapis.com/user/shop_errors\""
      comparison      = "COMPARISON_GT"
      threshold_value = 5
      duration        = "300s"
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      Customer impact
      Visitors of shop.example see an error instead of the page. Orders can be lost.

      What happens if not handled
      Every visitor keeps seeing the error until the next release or restart.

      Priority
      P2: act today. Product set it, because each hour without pages loses sales.

      Do now
      1. Open the failing log entries linked in this alert.
      2. Check the last release; if it is the cause, roll it back.
      3. Confirm the fix: the error count falls below 5.

      Investigate
      Error log view, then the service logs for the failed URL.
    EOT

    links {
      display_name = "Error logs"
      url          = "https://shop.example/dashboards/errors"
    }
  }
}
