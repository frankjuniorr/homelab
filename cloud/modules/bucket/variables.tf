variable "name" {
  description = "Globally unique bucket name."
  type        = string
}

variable "location" {
  description = "Bucket region."
  type        = string
}

variable "storage_class" {
  description = "Only STANDARD is covered by the free tier."
  type        = string
  default     = "STANDARD"
}

variable "noncurrent_version_days" {
  description = "Days an old object version is kept."
  type        = number
}

variable "soft_delete_days" {
  description = "Days a deleted object can still be restored (it counts as stored data). 0 or 7 to 90."
  type        = number
}
