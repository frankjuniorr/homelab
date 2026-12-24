terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }

  # Bucket name comes from backend.hcl (git-ignored): `just cloud-init`
  backend "gcs" {
    prefix = "homelab"
  }
}
