provider "google" {
  project = var.project_id
  region  = var.region

  # Billing and budget APIs require a quota project when using user credentials (ADC)
  user_project_override = true
  billing_project       = var.project_id
}
