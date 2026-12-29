# cloud/ — GCP with Terraform

Offsite backup destination (Google Cloud Storage, free tier) and the Places API key of the Zen API. Only the GCP project and the state bucket are created by hand; everything else is declared here.

```bash
just cloud-login   # Application Default Credentials
just cloud-init    # needs backend.hcl (copy backend.hcl.example)
just cloud-plan    # needs terraform.tfvars (copy terraform.tfvars.example)
just cloud-apply   # applies the saved plan
just cloud-keys    # keys and restic passwords into 1Password and the vault (see below)
just cloud-places-key  # Places API key into 1Password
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
- **Permissions:** writers can create and read, and delete only restic's `locks/`, so each restic repository must sit at the **root** of its bucket. `restic-prune` can delete; its key never goes to a backed up machine. It is also used by the Kestra flow `backup-prune`, through a copy in the 1Password vault "Homelab | Kestra" (see `stacks/CLAUDE.md`).
- **Free tier:** `us-east1`, `us-west1` or `us-central1`, Standard class, 5 GiB in total. Old versions and soft-deleted objects count against it.
- **Never commit** `terraform.tfvars`, `backend.hcl`, plans or state (public repo), and never create service account keys in Terraform (they would be stored in the state).
- Commit `.terraform.lock.hcl`.

## Places API (`places.tf`)

**Not used since 2026-12-28** (the terms of the Places API do not allow what the Zen API needed, which now reads OpenStreetMap); kept until Frank decides to destroy it. Made for the Zen API (billed by call). An API key restricted to `places.googleapis.com` and a daily quota on Nearby Search (`places_searches_per_day`, 160, inside the 5,000 free calls a month). Unlike service account keys, this key does stay in the state (private bucket). After `just cloud-apply`: `just cloud-places-key`. Changing the list of `services` makes a full plan want to replace the budget (its data source is read late): apply the new services first with `-target`.

## Service account keys (`just cloud-keys`)

The organization policy `iam.disableServiceAccountKeyCreation` blocks new keys (JSON and HMAC). To create or rotate them, lift it for this project only and restore it right after; existing keys keep working. It needs `roles/orgpolicy.policyAdmin` on the organization (grant it for the operation and remove it).

```bash
gcloud resource-manager org-policies disable-enforce iam.disableServiceAccountKeyCreation --project=<id>
just cloud-keys
gcloud resource-manager org-policies delete iam.disableServiceAccountKeyCreation --project=<id>
```
