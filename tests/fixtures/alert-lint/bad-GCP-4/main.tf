resource "google_monitoring_alert_policy" "shop_pages_slow" {
  display_name = "[P2] Visitors wait too long for the shop pages (prod)"
  combiner     = "OR"
  severity     = "ERROR"

  user_labels = {
    priority = "p2"
    tier     = "act-now"
    family   = "shop-latency"
    signal   = "state"
  }

  notification_channels = local.p2_channels

  alert_strategy {
    notification_prompts = ["OPENED"]
  }

  conditions {
    display_name = "Page latency is high"
    condition_prometheus_query_language {
      query    = "histogram_quantile(0.95, rate(shop_latency_bucket[5m])) > 2"
      duration = "300s"
    }
  }

  conditions {
    display_name = "Checkout latency is high"
    condition_prometheus_query_language {
      query    = "histogram_quantile(0.95, rate(checkout_latency_bucket[5m])) > 2"
      duration = "300s"
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      Customer impact
      Visitors of shop.example wait several seconds for each page. Some leave.

      What happens if not handled
      Slow pages keep costing sales until the load or the fault is removed.

      Priority
      P2: act today. Product set it, because slow pages lose sales over hours, not minutes.

      Do now
      1. Open the latency dashboard linked in this alert.
      2. Check the last release; if it is the cause, roll it back.
      3. Confirm the fix: the 95th percentile falls below 2 seconds.

      Investigate
      Latency dashboard, then the slowest requests in the service logs.
    EOT

    links {
      display_name = "Latency dashboard"
      url          = "https://shop.example/dashboards/latency"
    }
  }
}
