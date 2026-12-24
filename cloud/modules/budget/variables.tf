variable "billing_account" {
  type = string
}

variable "project_number" {
  type = string
}

variable "amount" {
  description = "Whole units of the billing account currency."
  type        = number
}
