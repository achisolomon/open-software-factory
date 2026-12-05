resource "google_monitoring_alert_policy" "disk_p3" {
  display_name = "[P3] Disk of the shop volume is filling up (prod)"
  combiner     = "OR"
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

    notification_rate_limit {
      period = "3600s"
    }
  }

  conditions {
    display_name = "Level P3"
    condition_matched_log {
      filter = "resource.type=\"gce_instance\" AND jsonPayload.alert_level = \"P3\""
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
  combiner     = "OR"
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

    notification_rate_limit {
      period = "3600s"
    }
  }

  conditions {
    display_name = "Level P2"
    condition_matched_log {
      filter = "resource.type=\"gce_instance\" AND jsonPayload.alert_level = \"P2\""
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

    notification_rate_limit {
      period = "3600s"
    }
  }

  conditions {
    display_name = "Level P1"
    condition_matched_log {
      filter = "resource.type=\"gce_instance\" AND jsonPayload.alert_level = \"P1\""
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
