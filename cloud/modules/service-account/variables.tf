variable "account_id" {
  description = "Service account ID (6 to 30 characters)."
  type        = string
}

variable "display_name" {
  type = string
}

variable "bucket_roles" {
  description = "Roles granted on buckets, keyed by a name that is stable across plans."
  type = map(object({
    bucket = string
    role   = string
    condition = optional(object({
      title      = string
      expression = string
    }))
  }))
}
