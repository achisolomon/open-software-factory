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
    display_name = "Shop probe is very slow"
    condition_threshold {
      filter          = "metric.type=monitoring.googleapis.com/uptime_check/request_latency"
      comparison      = "COMPARISON_GE"
      threshold_value = 5000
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

resource "google_monitoring_alert_policy" "shop_pages_slow" {
  display_name = "[P3] Shop pages load slowly (prod)"
  combiner     = "AND_WITH_MATCHING_RESOURCE"
  severity     = "WARNING"

  user_labels = {
    priority = "p3"
    tier     = "early"
    family   = "shop-pages"
  }

  notification_channels = local.p3_channels

  alert_strategy {
    notification_prompts = ["OPENED"]
  }

  conditions {
    display_name = "Shop probe is slow"
    condition_threshold {
      filter          = "metric.type=monitoring.googleapis.com/uptime_check/request_latency"
      comparison      = "COMPARISON_GE"
      threshold_value = 2000
      duration        = "600s"
    }
  }

  conditions {
    display_name = "Shop probe is not very slow"
    condition_threshold {
      filter          = "metric.type=monitoring.googleapis.com/uptime_check/request_latency"
      comparison      = "COMPARISON_LT"
      threshold_value = 5000
      duration        = "600s"
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      Customer impact
      Visitors of shop.example wait longer for each page. Some leave before the page shows.

      What happens if not handled
      The slowness can grow into the outage that the P2 alert of this family reports.

      Priority
      P3: look this week. Product set it, because slow pages cost fewer sales than missing ones.

      Do now
      1. Open the slow URL and the latency in this alert.
      2. Check whether a release or a traffic peak started the slowness.
      3. Confirm the fix: the latency stays under 2 seconds for 1 hour.

      Investigate
      Probe results dashboard, then the service metrics for the slow URL.
    EOT

    links {
      display_name = "Probe results"
      url          = "https://shop.example/dashboards/probe"
    }
  }
}
