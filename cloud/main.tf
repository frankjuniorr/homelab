locals {
  # One entry per bucket: add a line here to get a new one. Every setting is optional
  # (see modules/bucket/variables.tf). `writer` also creates a service account for it.
  buckets = {
    restic-homelab = { writer = true }
    restic-vps     = { writer = true }
    restic-local   = { writer = true }
  }

  services = [
    "apikeys.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudbilling.googleapis.com",
    "cloudquotas.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "iam.googleapis.com",
    "monitoring.googleapis.com",
    "places.googleapis.com",
    "storage.googleapis.com",
  ]

  writers = { for name, bucket in local.buckets : name => bucket if try(bucket.writer, false) }
}

resource "google_project_service" "this" {
  for_each = toset(local.services)

  service            = each.value
  disable_on_destroy = false
}

# Source of the project number and billing account, so neither has to be written down
data "google_project" "this" {
  project_id = var.project_id

  depends_on = [google_project_service.this]
}

module "bucket" {
  source   = "./modules/bucket"
  for_each = local.buckets

  name     = "homelab-${each.key}-${var.name_suffix}"
  location = var.region

  noncurrent_version_days = try(each.value.noncurrent_version_days, 14)
  soft_delete_days        = try(each.value.soft_delete_days, 7)

  depends_on = [google_project_service.this]
}

# Writers: create and read, never delete or overwrite, except restic's own lock files
module "writer" {
  source   = "./modules/service-account"
  for_each = local.writers

  account_id   = each.key
  display_name = "Backup writer for ${each.key}"

  bucket_roles = {
    create = { bucket = module.bucket[each.key].name, role = "roles/storage.objectCreator" }
    read   = { bucket = module.bucket[each.key].name, role = "roles/storage.objectViewer" }
    locks = {
      bucket = module.bucket[each.key].name
      role   = "roles/storage.objectUser"
      condition = {
        title      = "restic-locks-only"
        expression = "resource.name.startsWith(\"projects/_/buckets/${module.bucket[each.key].name}/objects/locks/\")"
      }
    }
  }

  depends_on = [google_project_service.this]
}

# Prune removes old data. Its key is kept off the machines being backed up
module "prune" {
  source = "./modules/service-account"

  account_id   = "restic-prune"
  display_name = "Backup prune (never stored on a backed up machine)"

  bucket_roles = {
    for name, _ in local.writers :
    name => { bucket = module.bucket[name].name, role = "roles/storage.objectUser" }
  }

  depends_on = [google_project_service.this]
}

module "budget" {
  source = "./modules/budget"

  billing_account = data.google_project.this.billing_account
  project_number  = data.google_project.this.number
  amount          = var.budget_amount

  depends_on = [google_project_service.this]
}

module "storage_alert" {
  source = "./modules/storage-alert"

  email         = var.alert_email
  threshold_gib = var.storage_alert_gib

  depends_on = [google_project_service.this]
}
