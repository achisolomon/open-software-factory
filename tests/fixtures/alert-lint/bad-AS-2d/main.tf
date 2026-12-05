resource "google_monitoring_alert_policy" "shop_pages_down" {
  display_name = "[P2] Visitors of the shop cannot load the shop pages, the product pages, the cart, the checkout or the order history pages at all (prod)"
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
    display_name = "Shop probe fails"
    condition_threshold {
      filter          = "metric.type=monitoring.googleapis.com/uptime_check/check_passed"
      comparison      = "COMPARISON_LT"
      threshold_value = 1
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
      3. Confirm the fix: the probe passes 2 runs in a row.

      Investigate
      Probe results dashboard, then the service logs for the failed URL.
    EOT

    links {
      display_name = "Probe results"
      url          = "https://shop.example/dashboards/probe"
    }
  }
}
