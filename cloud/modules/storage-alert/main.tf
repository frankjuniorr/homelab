resource "google_monitoring_notification_channel" "email" {
  display_name = "homelab e-mail"
  type         = "email"

  labels = {
    email_address = var.email
  }
}

resource "google_monitoring_alert_policy" "this" {
  display_name          = "homelab storage above ${var.threshold_gib} GiB"
  combiner              = "OR"
  notification_channels = [google_monitoring_notification_channel.email.id]

  conditions {
    display_name = "Stored bytes, all buckets"

    condition_threshold {
      filter          = "metric.type=\"storage.googleapis.com/storage/total_bytes\" AND resource.type=\"gcs_bucket\""
      comparison      = "COMPARISON_GT"
      threshold_value = var.threshold_gib * 1024 * 1024 * 1024
      duration        = "0s"

      # The metric is sampled once a day
      aggregations {
        alignment_period     = "86400s"
        per_series_aligner   = "ALIGN_MEAN"
        cross_series_reducer = "REDUCE_SUM"
      }
    }
  }
}
