# Homelab

<p align="left">
  <a href="http://creativecommons.org/licenses/by-nc-sa/4.0/">
    <img src="https://img.shields.io/badge/-CC_BY--SA_4.0-000000.svg?style=for-the-badge&logo=creative-commons&logoColor=white"/>
  </a>
  <img src="https://img.shields.io/badge/Ansible-black.svg?style=for-the-badge&logo=ansible&logoColor=white" alt="Ansible"/>
  <img src="https://img.shields.io/badge/Proxmox-E74C3C.svg?style=for-the-badge&logo=proxmox&logoColor=white" alt="Proxmox"/>
  <img src="https://img.shields.io/badge/Ubuntu-E95420.svg?style=for-the-badge&logo=ubuntu&logoColor=white" alt="Ubuntu"/>
  <img src="https://img.shields.io/badge/1Password-0094F5.svg?style=for-the-badge&logo=1password&logoColor=white" alt="1Password"/>
  <img src="https://img.shields.io/badge/Just-blue.svg?style=for-the-badge&logo=just&logoColor=white" alt="Just"/>
</p>

## Concept & Proposal

**Homelab** is a fully automated, reproducible personal infrastructure on **Proxmox**: Ansible builds the VMs and docker-compose runs the services. The homelab is treated as disposable: destroy it and rebuild it from scratch with two commands.

This monorepo replaces the former `homelab-iac` and `homelab-deploys` repositories (now archived).

### Current scope (Phase 1 — Foundation + early start of the user-apps phase)

| Service | Description |
|---|---|
| **Proxmox** | Hypervisor that hosts the VMs |
| **Home Assistant** | Home automation |
| **AdGuard Home** | DNS and ad blocking |
| **Tailscale** | Subnet router for remote access (works behind CGNAT) |
| **Cluster gateway** | Reverse proxy: `https://<service>.<domain>` with TLS, for cluster apps and LAN services (Caddy on `netuno` is disabled; its root CA stays) |
| **Glances** | Quick host/container monitor |
| **Atuin** | Self-hosted shell-history sync server (end-to-end encrypted; on the Kubernetes cluster, data in PostgreSQL) |
| **Homepage** | Start page with shortcuts to the homelab, the router and the VPS services (runs on the Kubernetes cluster) |
| **Duplicati** | Encrypted, versioned off-site backup of the stack data (Google Drive) |
| **Wiki.js** | Documentation wiki of the homelab and its projects (on the Kubernetes cluster, Helm chart in `k8s/wikijs`, data in PostgreSQL) |
| **Kestra** | Operations flows (create and remove apps, routines), Helm chart in `k8s/kestra`; no SSH and no vault password, secrets from 1Password |
| **PostgreSQL** | Central database server for the apps on the Kubernetes cluster (only the nodes may connect; daily dumps) |
| **Garage** | S3 object storage for the apps on the Kubernetes cluster (only the nodes may connect; daily bucket mirror) |
| **Garage Console** | Web and terminal interfaces for Garage ([repo](https://github.com/frankjuniorr/garage-console)). On the Kubernetes cluster (Helm chart in `k8s/garage-console`), `https://garage.<domain>` |
| **Acervo** | Report jobs (image of a private repo), started by the Kestra flow `homelab.acervo.acervo-job`; data in the Garage bucket `acervo`. Pages at `https://acervo.<domain>` (LAN/VPN only). Chart in `k8s/acervo` |
| **Startpage** | Browser start page ("home"), a front-end over the Homepage ([repo](https://github.com/frankjuniorr/startpage)). On the Kubernetes cluster (Helm chart in `k8s/startpage`, links in PostgreSQL, Home Assistant state on its dashboard; the `release-app` and `remove-app` flows add and remove the links of the apps), `https://home.<domain>` |
| **CALM** | Collections catalog — first user app. On the Kubernetes cluster (Helm chart in `k8s/calm`, data in PostgreSQL and Garage). The former compose stack on `netuno` is disabled; its data is kept there |

Each docker service has a feature flag (`<name>_enabled` in `stacks/group_vars/all/stacks.yml`). Backups, in daily order: PostgreSQL dumps and the Garage bucket mirror (02:30) → Proxmox `vzdump` of both VMs (03:00, keeps 3 daily) → (Duplicati to Google Drive, currently disabled) → restic to Google Cloud Storage (04:45, `backup_enabled`; it also takes the Home Assistant native backup made at 02:30, `backup_haos_enabled`). Retention of the buckets: the Kestra flow `backup-prune` (Sundays 09:00), or by hand with `just backup-prune` (`--dry-run` to preview).

The **user-apps phase has started early** with CALM; more user apps will follow on the cluster, as Helm charts kept in this repo. The **Kubernetes phase** is under way (cluster VMs, K3s, Argo CD and networking in `k8s/`, central PostgreSQL and Garage on `netuno`). The remaining phases (media/cloud, monitoring) are **roadmap only**: they come back to the code one phase at a time.

---

## Repository layout

```
homelab/
├── infra/      # Ansible: Proxmox template, VMs (netuno, terra, K8s nodes), VM notes, daily vzdump job, Docker install, local SSH
├── stacks/     # Ansible + compose: AdGuard, Tailscale, Duplicati, Glances, PostgreSQL, Garage, CALM, Caddy on netuno
├── cloud/      # Terraform: GCP buckets for offsite backup, service accounts, budget and storage alerts
├── shared/     # single inventory (Ansible-Vault encrypted) + sample + callback plugin
├── scripts/    # dependency check, doctor, pre-commit hook + secrets guard (check-secrets.py), PR review
├── images/     # icons used in Proxmox notes
├── Justfile    # single entry point
└── CLAUDE.md   # guidance for AI assistants (plus one per layer)
```

---

## Prerequisites

| Tool | Purpose |
| :--- | :--- |
| [Just](https://github.com/casey/just) | Command runner for all tasks. |
| [Ansible](https://www.ansible.com/) | Orchestration (includes Ansible-Vault). |
| [1Password CLI](https://developer.1password.com/docs/cli/) | Retrieves the SSH keypair. |
| Python 3 + `paramiko`, `proxmoxer`, `requests`, `watchdog` | Custom SSH module, Proxmox API, output plugin (checked by `just init`). |
| [Terraform](https://developer.hashicorp.com/terraform) + [gcloud](https://cloud.google.com/sdk) | Cloud resources in `cloud/`. |
| [gum](https://github.com/charmbracelet/gum) | Optional: `just doctor` and `just pr-review`. |

---

## Getting started

```bash
just init-hosts        # copy shared/hosts.sample.yaml → shared/hosts.yaml and fill it in
just secrets-keygen    # create the vault password (~/.config/homelab-iac/.vault_pass)
just secrets-edit      # fill in / edit the encrypted inventory
just secrets-edit stacks   # stack secrets (AdGuard hash, Tailscale auth key, Duplicati, PostgreSQL, Garage, Wiki.js admin, Kestra admin, optional CALM tokens)
just init              # hook, dependency check, Galaxy collections, local SSH + /etc/hosts
just deploy            # infra → stacks
```

### Commands

| Command | Description |
| :--- | :--- |
| `just deploy` | Full deploy: VMs and Docker host, then the compose stacks. |
| `just deploy-infra` / `just deploy-vms` | Infra layer only (everything / only the VMs). |
| `just deploy-k8s` | Install/upgrade K3s on the cluster nodes (also part of `just deploy-infra`). Kubeconfig: `KUBECONFIG=~/.kube/homelab.yaml`. |
| `just deploy-argocd [revision]` | Bootstrap Argo CD and the root app. Afterwards, changes under `k8s/` deploy by merging to `main`. UI: `https://argocd.<domain>`. |
| `just k8s-ca` | Create/renew the cluster's intermediate CA (signed by Caddy's root on netuno) as a SealedSecret. |
| `just deploy-notes` | Rewrite the Proxmox Notes of the VMs (also part of `just deploy-infra`). |
| `just deploy-ssh-hostkeys` | Make the Ubuntu VMs keep their SSH host keys when cloud-init runs again. |
| `just deploy-ha-dns` | Set the Home Assistant static IP and DNS (AdGuard only, public fallback off). If `netuno` is down, Home Assistant resolves no name. |
| `just deploy-ha-config` | Push the managed Home Assistant `configuration.yaml` (validated, rolled back on failure, restarts the core). |
| `just deploy-ha-addons` | Install/configure/start the declared Home Assistant apps (File editor, Samba share, Terminal & SSH); also part of `just deploy-infra`. |
| `just mount-ha` | Mount the Home Assistant Samba share (`config`) at `~/mnt/haos` (CIFS + fstab automount; needs sudo). |
| `just k8s-atuin` | Seal the database connection of the Atuin running on the cluster. |
| `just k8s-homepage` | Render and seal the secrets of the Homepage running on the cluster. |
| `just k8s-wikijs` | Seal the database connection and the first admin account of Wiki.js. |
| `just k8s-kestra` | Seal the Kestra database connection, first login and 1Password service account token. |
| `just kestra-flows` | Upload the flows of `k8s/kestra/flows` to Kestra (flows are never synced from `main`): create, release and remove apps, collect logs, health check. |
| `just app-new <name> [--database] [--bucket]` | Create or reapply an app of `apps.yaml`: chart, Argo CD app, database, bucket and sealed secrets (including the ones declared under `secrets:`, generated or read from 1Password). |
| `just app-disable <name>` | Take the app off the cluster (after merge), keeping its data. |
| `just app-purge <name>` | Destroy the data of a disabled app, after a final dump. |
| `just k8s-garage-console` | Seal the login and Garage connections of the Garage Console. |
| `just k8s-acervo` | Seal the Acervo job settings and the token that pulls its private image. |
| `just k8s-startpage` | Seal the database connection, the Home Assistant access and the initial links of the Startpage. |
| `just k8s-calm` | Seal the database, object storage and integration secrets of the CALM running on the cluster. |
| `just upload-asset <file> [name]` | Upload or replace a public image: `https://assets.<domain>/<name>` (Garage). |
| `just deploy-stacks [adguard\|tailscale\|duplicati\|glances\|postgres\|garage\|calm\|caddy\|backup]` | Stacks layer only (or a single stack). |
| `just update` / `update-guests` / `update-proxmox` | OS updates. |
| `just cloud-login` / `cloud-init` / `cloud-plan` / `cloud-apply` / `cloud-fmt` / `cloud-places-key` | GCP resources with Terraform: authenticate, initialize, preview, apply the saved plan, format (checked by CI), copy the Places API key to 1Password (see `cloud/CLAUDE.md`). |
| `just start` / `just stop` | Power the VMs on / off. |
| `just destroy` / `just destroy-infra` | Tear everything down / only the VMs. |
| `just secrets-edit\|view\|encrypt\|decrypt [hosts\|stacks]` | Manage the encrypted files. |
| `just trust-ca` | Trust Caddy's root CA on this machine (system + browsers); also runs in `just init` / `just deploy`. |
| `just urls` | Print the HTTPS URLs of the **enabled** services (Proxmox, AdGuard, Duplicati, Glances, Homepage, Atuin, CALM, Garage Console, Startpage, Home Assistant). |
| `just doctor` | Health check, incl. a Services Deep Dive (flag vs. actual state per docker service, VM/host services). |
| `just plugin on\|off` | Toggle the aesthetic output plugin (off for debugging). |

### Manual steps after the first deploy
1. Router: set the DHCP DNS to `192.168.1.51` (keep a secondary). `terra` (`192.168.1.54`) and `netuno` (`192.168.1.51`) get their fixed IPs automatically.
2. Home Assistant onboarding at `http://<terra IP>` (or `https://ha.<domain>` once the cluster gateway is up).
3. Tailscale admin console: approve the subnet route, disable key expiry, add split-DNS for the internal domain.
4. Trust the Caddy root CA: automatic on the control machine (`just trust-ca`); on other devices (phone etc.) install `/opt/stacks/caddy/data/caddy/pki/authorities/local/root.crt` from netuno, otherwise browsers warn.
5. Home Assistant reverse-proxy trust for the cluster gateway (`configuration.yaml` + `.storage/http`) is applied automatically by `just deploy-infra` / `just deploy-ha-config`.
6. AdGuard UI → DNS rewrites: `*.<domain>` → `192.168.1.240` (the cluster gateway); the `adguard` tag keeps it there.
7. Duplicati: UI at `https://duplicati.<domain>` — create the Google Drive job by hand following the runbook in `stacks/CLAUDE.md` ("Duplicati job runbook"), then run a real restore test.

---

## License

See [LICENSE](LICENSE).
