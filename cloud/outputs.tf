output "buckets" {
  description = "Bucket names by key."
  value       = { for key, bucket in module.bucket : key => bucket.name }
}

output "service_accounts" {
  description = "Service account e-mails. Keys are created outside Terraform, so they never enter the state."
  value = merge(
    { for key, writer in module.writer : key => writer.email },
    { prune = module.prune.email },
  )
}
