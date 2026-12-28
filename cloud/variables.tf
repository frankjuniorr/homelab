variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "region" {
  description = "Region of the buckets. Only these three are covered by the Cloud Storage free tier."
  type        = string
  default     = "us-east1"

  validation {
    condition     = contains(["us-east1", "us-west1", "us-central1"], var.region)
    error_message = "The free tier only covers us-east1, us-west1 and us-central1."
  }
}

variable "name_suffix" {
  description = "Random suffix that makes bucket names globally unique."
  type        = string
}

variable "alert_email" {
  description = "Address that receives the storage alert."
  type        = string
  sensitive   = true
}

variable "budget_amount" {
  description = "Monthly budget, in whole units of the billing account currency."
  type        = number
  default     = 5
}

variable "storage_alert_gib" {
  description = "Alert when all buckets together hold more than this (free tier: 5 GiB)."
  type        = number
  default     = 4
}

variable "places_searches_per_day" {
  description = "Daily quota of Nearby Search calls (free tier: 5,000 a month)."
  type        = number
  default     = 160
}
