# Places API (New), used by the Zen API to name what is around the phone. It is billed by call: the
# daily quota keeps it inside the free 5,000 "Nearby Search Pro" calls of a month (160 x 31 = 4,960).

resource "google_apikeys_key" "places" {
  name         = "zen-api-places"
  display_name = "Zen API - Places"

  restrictions {
    api_targets {
      service = "places.googleapis.com"
    }
  }

  depends_on = [google_project_service.this]
}

resource "google_cloud_quotas_quota_preference" "places_nearby" {
  parent        = "projects/${var.project_id}"
  name          = "places-search-nearby-per-day"
  service       = "places.googleapis.com"
  quota_id      = "SearchNearbyRequestPerDayPerProject"
  justification = "Keep the project inside the free monthly calls."

  quota_config {
    preferred_value = var.places_searches_per_day
  }

  # lowering a quota by this much needs to be said out loud
  ignore_safety_checks = "QUOTA_DECREASE_PERCENTAGE_TOO_HIGH"

  depends_on = [google_project_service.this]
}
