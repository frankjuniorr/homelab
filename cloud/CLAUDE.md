# cloud/ — GCP with Terraform

Offsite backup destination (Google Cloud Storage, free tier). Only the GCP project and the state bucket are created by hand; everything else is declared here.

```bash
just cloud-login   # Application Default Credentials
just cloud-init    # needs backend.hcl (copy backend.hcl.example)
just cloud-plan    # needs terraform.tfvars (copy terraform.tfvars.example)
just cloud-apply   # applies the saved plan
just cloud-fmt     # format; CI (.github/workflows/terraform.yml) fails on unformatted .tf files
```

| Module | Creates |
|---|---|
| `modules/bucket` | Private Standard bucket with versioning, soft delete and cleanup rules |
| `modules/service-account` | Service account and its roles on buckets |
| `modules/budget` | Monthly budget with e-mail thresholds |
| `modules/storage-alert` | Alert on the total stored bytes |

- **New bucket:** one entry in `local.buckets` (`main.tf`). `writer = true` also creates its service account.
- **Removing a bucket** is blocked (`prevent_destroy`): empty it and use `terraform state rm` on purpose.
- **Permissions:** writers can create and read, and delete only restic's `locks/`, so each restic repository must sit at the **root** of its bucket. `restic-prune` can delete; its key never goes to a backed up machine.
- **Free tier:** `us-east1`, `us-west1` or `us-central1`, Standard class, 5 GiB in total. Old versions and soft-deleted objects count against it.
- **Never commit** `terraform.tfvars`, `backend.hcl`, plans or state (public repo), and never create service account keys in Terraform (they would be stored in the state).
- Commit `.terraform.lock.hcl`.
