resource "google_monitoring_alert_policy" "disk_p3" {
  display_name = "[P3] Disk of the shop volume is filling up (prod)"
  combiner     = "AND_WITH_MATCHING_RESOURCE"
  severity     = "WARNING"

  user_labels = {
    priority = "p3"
    tier     = "early"
    family   = "shop-disk"
    signal   = "state"
  }

  notification_channels = local.p3_channels

  alert_strategy {
    notification_prompts = ["OPENED"]

  }

  conditions {
    display_name = "Disk above 80"
    condition_threshold {
      filter          = "metric.type=agent.googleapis.com/disk/percent_used"
      comparison      = "COMPARISON_GE"
      threshold_value = 80
      duration        = "300s"
    }
  }
  conditions {
    display_name = "Disk below 85"
    condition_threshold {
      filter          = "metric.type=agent.googleapis.com/disk/percent_used"
      comparison      = "COMPARISON_LT"
      threshold_value = 85
      duration        = "300s"
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      Customer impact
      Disk on the shop volume is filling up. Writes will fail when it is full.

      What happens if not handled
      The shop stops saving orders once the disk is full.

      Priority
      P3: look this week. Product set it, because a full disk stops sales.

      Do now
      1. Open the volume in the dashboard linked in this alert.
      2. Remove old exports from the volume or grow it.
      3. Confirm the fix: disk use falls below the level of this alert.

      Investigate
      Disk dashboard, then the service logs for write errors.
    EOT

    links {
      display_name = "Disk dashboard"
      url          = "https://shop.example/dashboards/disk"
    }
  }
}

resource "google_monitoring_alert_policy" "disk_p3b" {
  display_name = "[P3] Disk of the shop volume is filling up (prod)"
  combiner     = "AND_WITH_MATCHING_RESOURCE"
  severity     = "WARNING"

  user_labels = {
    priority = "p3"
    tier     = "early"
    family   = "shop-disk"
    signal   = "state"
  }

  notification_channels = local.p3_channels

  alert_strategy {
    notification_prompts = ["OPENED"]

  }

  conditions {
    display_name = "Disk above 85"
    condition_threshold {
      filter          = "metric.type=agent.googleapis.com/disk/percent_used"
      comparison      = "COMPARISON_GE"
      threshold_value = 85
      duration        = "300s"
    }
  }
  conditions {
    display_name = "Disk below 90"
    condition_threshold {
      filter          = "metric.type=agent.googleapis.com/disk/percent_used"
      comparison      = "COMPARISON_LT"
      threshold_value = 90
      duration        = "300s"
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      Customer impact
      Disk on the shop volume is filling up. Writes will fail when it is full.

      What happens if not handled
      The shop stops saving orders once the disk is full.

      Priority
      P3: look this week. Product set it, because a full disk stops sales.

      Do now
      1. Open the volume in the dashboard linked in this alert.
      2. Remove old exports from the volume or grow it.
      3. Confirm the fix: disk use falls below the level of this alert.

      Investigate
      Disk dashboard, then the service logs for write errors.
    EOT

    links {
      display_name = "Disk dashboard"
      url          = "https://shop.example/dashboards/disk"
    }
  }
}

resource "google_monitoring_alert_policy" "disk_p2" {
  display_name = "[P2] Disk of the shop volume is filling up (prod)"
  combiner     = "AND_WITH_MATCHING_RESOURCE"
  severity     = "ERROR"

  user_labels = {
    priority = "p2"
    tier     = "act-now"
    family   = "shop-disk"
    signal   = "state"
  }

  notification_channels = local.p2_channels

  alert_strategy {
    notification_prompts = ["OPENED"]

  }

  conditions {
    display_name = "Disk above 90"
    condition_threshold {
      filter          = "metric.type=agent.googleapis.com/disk/percent_used"
      comparison      = "COMPARISON_GE"
      threshold_value = 90
      duration        = "300s"
    }
  }
  conditions {
    display_name = "Disk below 95"
    condition_threshold {
      filter          = "metric.type=agent.googleapis.com/disk/percent_used"
      comparison      = "COMPARISON_LT"
      threshold_value = 95
      duration        = "300s"
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      Customer impact
      Disk on the shop volume is filling up. Writes will fail when it is full.

      What happens if not handled
      The shop stops saving orders once the disk is full.

      Priority
      P2: act today. Product set it, because a full disk stops sales.

      Do now
      1. Open the volume in the dashboard linked in this alert.
      2. Remove old exports from the volume or grow it.
      3. Confirm the fix: disk use falls below the level of this alert.

      Investigate
      Disk dashboard, then the service logs for write errors.
    EOT

    links {
      display_name = "Disk dashboard"
      url          = "https://shop.example/dashboards/disk"
    }
  }
}

resource "google_monitoring_alert_policy" "disk_p1" {
  display_name = "[P1] Disk of the shop volume is filling up (prod)"
  combiner     = "OR"
  severity     = "CRITICAL"

  user_labels = {
    priority = "p1"
    tier     = "act-now"
    family   = "shop-disk"
    signal   = "state"
  }

  notification_channels = local.p1_channels

  alert_strategy {
    notification_prompts = ["OPENED"]

  }

  conditions {
    display_name = "Disk above 95"
    condition_threshold {
      filter          = "metric.type=agent.googleapis.com/disk/percent_used"
      comparison      = "COMPARISON_GE"
      threshold_value = 95
      duration        = "300s"
    }
  }

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      Customer impact
      Disk on the shop volume is filling up. Writes will fail when it is full.

      What happens if not handled
      The shop stops saving orders once the disk is full.

      Priority
      P1: act now. Product set it, because a full disk stops sales.

      Do now
      1. Open the volume in the dashboard linked in this alert.
      2. Remove old exports from the volume or grow it.
      3. Confirm the fix: disk use falls below the level of this alert.

      Investigate
      Disk dashboard, then the service logs for write errors.
    EOT

    links {
      display_name = "Disk dashboard"
      url          = "https://shop.example/dashboards/disk"
    }
  }
}
