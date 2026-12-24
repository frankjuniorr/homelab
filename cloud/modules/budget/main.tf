# Sent to the billing account administrators
resource "google_billing_budget" "this" {
  billing_account = var.billing_account
  display_name    = "homelab monthly budget"

  budget_filter {
    projects = ["projects/${var.project_number}"]

    # Discount the free tier but not trial credits, so real spend shows up during the trial too
    credit_types_treatment = "INCLUDE_SPECIFIED_CREDITS"
    credit_types           = ["FREE_TIER"]
  }

  amount {
    specified_amount {
      units = tostring(var.amount)
    }
  }

  dynamic "threshold_rules" {
    for_each = [0.5, 0.9, 1.0]

    content {
      threshold_percent = threshold_rules.value
    }
  }

  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "FORECASTED_SPEND"
  }
}
