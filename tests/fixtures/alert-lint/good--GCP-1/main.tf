resource "google_monitoring_alert_policy" "shop_errors_logged" {
  display_name = "[P1] Visitors cannot complete an order on the shop (prod)"
  combiner     = "OR"
  severity     = "CRITICAL"

  user_labels = {
    priority = "p1"
    tier     = "act-now"
    family   = "shop-orders"
    signal   = "event"
  }

  notification_channels = local.p1_channels

  alert_strategy {
    notification_prompts = ["OPENED", "CLOSED"]

    notification_rate_limit {
      period = "3600s"
    }
  }

  conditions {
    display_name = "Order errors"
    condition_threshold {
      filter = "resource.type=\"cloud_run_revision\" AND severity>=ERROR"
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "60s"
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      Customer impact
      Visitors of shop.example cannot pay. Every failed order is lost revenue.

      What happens if not handled
      No order completes until the error is fixed.

      Priority
      P1: act now. Product set it, because each minute without orders loses sales.

      Do now
      1. Open the failing log entry linked in this alert.
      2. Check the last release; if it is the cause, roll it back.
      3. Confirm the fix: a test order completes.

      Investigate
      Order log view, then the payment provider status page.
    EOT

    links {
      display_name = "Order logs"
      url          = "https://shop.example/dashboards/orders"
    }
  }
}
