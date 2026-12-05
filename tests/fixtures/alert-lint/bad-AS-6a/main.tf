resource "google_monitoring_alert_policy" "shop_pages_down" {
  display_name = "[P2] Visitors cannot load the shop pages (prod)"
  combiner     = "OR"
  severity     = "ERROR"

  user_labels = {
    priority = "p2"
    tier     = "act-now"
    family   = "shop-pages"
    signal   = "state"
  }

  notification_channels = local.p2_channels

  alert_strategy {
    notification_prompts = ["OPENED"]
  }

  conditions {
    display_name = "Shop receives no requests"
    condition_threshold {
      filter          = "metric.type=run.googleapis.com/request_count"
      comparison      = "COMPARISON_LT"
      threshold_value = 0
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
      1. Open the failed URL and status in this alert.
      2. Check the last release; if it is the cause, roll it back.
      3. Confirm the fix: the request count rises above zero.

      Investigate
      Request dashboard, then the service logs for the failed URL.
    EOT

    links {
      display_name = "Request dashboard"
      url          = "https://shop.example/dashboards/requests"
    }
  }
}
