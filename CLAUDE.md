# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

`homelab` is a **monorepo** (public on GitHub) that provisions and runs a personal homelab on **Proxmox**: Ansible creates the VMs, docker-compose stacks run the services. It replaces the former `homelab-iac` and `homelab-deploys` repos (archived).

**Current scope = Phase 1 (Foundation) + the early start of the user-apps phase + the start of the Kubernetes phase + Garage object storage** (cluster VMs, K3s, Argo CD, Sealed Secrets, MetalLB, Envoy Gateway and cert-manager; apps on it: Homepage, Atuin, CALM, Wiki.js, Garage Console, Kestra, Startpage and the Acervo jobs) (first user app: CALM, on the cluster; its former netuno stack is disabled; more user apps will come soon, on the cluster, always as Helm charts kept in this repo). The other later phases (media/cloud, Kubernetes + GitOps, monitoring) are re-introduced gradually, **one phase at a time**. Do not add code for phases that are not being implemented.

```
infra/    →  stacks/    →  k8s/ (Argo CD, from main)
Proxmox VMs   docker-compose on netuno
```

| Directory | Role | Details |
|---|---|---|
| `infra/` | Proxmox layer: cloud-init template, VMs `netuno` (Docker host) and `terra` (Home Assistant OS, incl. its apps), daily `vzdump`, Docker install, local SSH/`/etc/hosts`, local Samba mount of HA | `infra/CLAUDE.md` |
| `stacks/` | Workload layer: compose stacks on `netuno` — AdGuard, Tailscale, Duplicati, Glances (monitor), PostgreSQL (central database for the cluster apps), Garage (S3 object storage for the cluster apps), CALM (disabled, moved to the cluster), Caddy (disabled, replaced by the cluster gateway); plus the offsite restic backup (systemd timer, not a stack; also carries the Home Assistant native backup) | `stacks/CLAUDE.md` |
| `k8s/` | GitOps: `bootstrap/root.yaml` (app of apps), `apps/` (one Argo CD Application per component), `argocd/` (Argo CD itself). Argo CD reads `main` from GitHub. Secrets only as SealedSecret — plain `Secret` manifests are blocked by the guard. | |
| `cloud/` | GCP with Terraform: offsite backup buckets, service accounts, budget and storage alerts, the Places API key and quota of the Zen API. Applied by hand with `just cloud-plan` / `cloud-apply`. | `cloud/CLAUDE.md` |
| `shared/` | Single inventory `hosts.yaml` (Ansible-Vault encrypted) + `hosts.sample.yaml` + the `beautiful_output` callback plugin | below |
| `scripts/` | `check_dependencies.sh`, `doctor.sh`, `pre-commit.sh`, `pr-review.sh`, icon tools | |
| `images/` | Icons used in Proxmox notes | |

Always work from the repo root with `just`; each layer's playbooks live in its own directory and read the shared inventory (`shared/hosts.yaml`) through its `ansible.cfg`.

## Ignored Directories

`backup-no-git/` is intentionally excluded from Git and from Claude's context. Do not read or modify it.

## Common Commands

```bash
# First-time setup
just init-hosts        # Copy shared/hosts.sample.yaml → shared/hosts.yaml (once)
just secrets-keygen    # Create the vault password at ~/.config/homelab-iac/.vault_pass
just secrets-edit      # Edit the encrypted inventory   (just secrets-edit stacks → stack secrets)
just init              # Hook + dependency check + Galaxy collections + local SSH config and /etc/hosts

# Deploy
just deploy            # infra → stacks
just cloud-plan        # preview the GCP resources (cloud/); `just cloud-apply` applies the saved plan
just deploy-infra      # VMs, daily vzdump job, Docker on netuno (template 900 is deleted at the end)
just deploy-argocd     # one-time bootstrap of Argo CD + root app (kubectl + ~/.kube/homelab.yaml); after that, merge to main to deploy
just k8s-homepage      # render + seal the cluster Homepage secrets (services.yaml from the vault); commit the result
just k8s-atuin         # seal the Atuin database connection (only when the password or netuno IP change)
just k8s-wikijs        # seal the Wiki.js database connection and first admin account
just k8s-calm          # seal the CALM connections (PostgreSQL, Garage, optional tokens; only when they change)
just app-new <name>    # create/reapply an app of apps.yaml (chart, database, bucket, secrets; needs `op` and the cluster)
just app-disable <name> # take it off the cluster keeping its data; `just app-purge <name>` destroys the data
just k8s-kestra        # seal the Kestra connection, login and 1Password token (needs `op` signed in)
just restic-prune-item # write the 1Password item used by the backup-prune flow (needs `op` signed in)
just kestra-flows      # upload the flows of k8s/kestra/flows to Kestra (never synced from main)
just k8s-garage-console # seal the Garage Console login and Garage connections (only when they change)
just k8s-acervo        # seal the Acervo job settings and image pull token (needs `op` signed in)
just k8s-startpage     # seal the Startpage database connection and initial links
just k8s-ca            # create/renew the cluster's intermediate CA (SealedSecret); valid 3 years
just deploy-k8s        # install/upgrade K3s on the cluster nodes (also part of deploy-infra); kubeconfig in ~/.kube/homelab.yaml
just deploy-notes      # rewrite the Proxmox Notes of the VMs (also part of deploy-infra)
just deploy-ssh-hostkeys # Ubuntu VMs keep their SSH host keys when cloud-init runs again (also part of deploy-infra)
just deploy-ha-dns      # HA static IP and DNS: AdGuard only, public fallback off (also part of deploy-infra)
just deploy-ha-config   # push the managed Home Assistant configuration.yaml (validate, rollback, restart core)
just deploy-ha-addons # install/configure/start the HA apps in `haos_addons` (File editor, Samba, Terminal & SSH); also in deploy-infra
just mount-ha          # mount the HA Samba share `config` at ~/mnt/haos (CIFS + fstab automount, needs sudo)
just deploy-stacks     # AdGuard → Tailscale → Duplicati → Glances → PostgreSQL → Garage → CALM → Caddy   (just deploy-stacks adguard | tailscale | duplicati | glances | postgres | garage | calm | caddy | backup)
just upload-asset <file|directory> [name] # send/replace files in the public assets bucket, https://assets.<domain>/<name> (never anything private)

# Operate
just update | update-guests | update-proxmox
just start | stop      # power the VMs on/off
just trust-ca         # trust Caddy's root CA on this machine (also part of init/deploy)
just urls              # print the service URLs (https://<service>.<domain> via the cluster gateway)
just doctor            # health check (needs `gum`)
just destroy           # remove VMs + template and clean local SSH files

# Debug
just plugin off        # disable the aesthetic output plugin to see raw Ansible errors
```

## Shared inventory (`shared/hosts.yaml`)

- Hosts: `proxmox`, `netuno` (Docker VM), `terra` (Home Assistant OS VM), `indra` (K8s control plane), `ganesha` and `lakshmi` (K8s workers); IPs live in the inventory. Groups: `proxmox_nodes`, `docker_hosts`, `haos_hosts`, `k8s_masters`, `k8s_workers`, `k8s_hosts`, `ubuntu_vms`, `vms_all`.
- Every VM gets a Proxmox "Notes" text (role `proxmox-write-notes`; descriptions in its `defaults`, keyed by inventory name). **A new VM needs an entry there.**
- **Single source of truth for IPs/VM sizing.** The stacks read it (e.g. `haos_ip` is derived from `hostvars['terra'].ansible_host`).
- Always encrypted in Git. `shared/hosts.sample.yaml` mirrors the structure with empty values — keep them in sync.

## Naming Conventions

| Resource | Scheme |
|---|---|
| VMs / future LXC | Solar-system planets (Portuguese): `netuno` (Docker VM), `terra` (Home Assistant). Free: `mercurio`, `venus`, `marte`, `jupiter`, `saturno`, `urano` |
| K8s nodes | masters: major Hindu gods (Indra, Brahma, Varuna); workers: minor gods (Ganesha, Lakshmi, Krishna) |

VM inventory keys (and SSH aliases) are their planet names (`netuno`, `terra`), matching `proxmox_vm_name`; the role stays in the group names (`docker_hosts`, `haos_hosts`). Never name the Docker VM's Linux user `docker` (clashes with the `docker` group).

## Ansible Conventions

- Task names: double quotes, English. Inventory: YAML only. Prefer native modules over `shell`/`command`. Roles must be idempotent. `gather_facts: false` by default.
- Tags: `proxmox-init`, `deploy-infra`, `vms`, `vzdump`, `haos-addons`, `haos-mount`, `docker`, `docker-stacks` (+ stack name), `notes`, `k3s`, `destroy-infra`, `update-all`, `update-guests`, `update-proxmox`.
- Never run `ansible-playbook` directly unless debugging; use `just`.

## Secrets Management

**PUBLIC repository — never commit real secrets, tokens, hashes, passwords or credential hints.**

- Encrypted files: `shared/hosts.yaml` (inventory + infra secrets) and `stacks/group_vars/all/vault.yml` (stack secrets). The pre-commit hook (`just install-hooks`) re-encrypts them if needed.
- **Secrets guard (pre-commit):** `scripts/check-secrets.py` runs from the hook (`just install-hooks`, also part of `just init`) and BLOCKS a commit when the staged changes contain secrets or personal data: unencrypted vault files, forbidden files (`.env`, keys, `TODO.md`, `*-no-git/`), known token formats (JWT, Tailscale, GitHub, OpenRouter, private keys, bcrypt), literal `password/token/secret: <value>`, any real value stored in the decrypted vault/inventory, and terms from a personal blocklist at `~/.config/homelab-iac/secrets-blocklist` (outside the repo; one regex per line). Matches are masked. False positive: add `secrets-ok` to the line; one-off bypass: `git commit --no-verify` (avoid — the repo is public). Run it by hand with `scripts/check-secrets.py` after `git add`.
- Vault password: `~/.config/homelab-iac/.vault_pass` (`chmod 600`); the path keeps its old name on purpose.
- `just secrets-edit [hosts|stacks]` for interactive edits. For programmatic edits: `just secrets-decrypt` → edit → `just secrets-encrypt` immediately, and never print decrypted values.
- Auth keys and passphrases also belong in the password manager.

## Renovate

`renovate.json` tracks the image versions in `stacks/group_vars/all/stacks.yml`. When a stack/image is added, add its `customManagers` entry. A local SessionStart hook (`.claude/hooks/session-start.sh`, wired in the git-ignored `.claude/settings.local.json`; it runs `renovate-prs.sh` and `plane-tasks.sh` and shows one combined summary line per script; the Plane one lists open cards In Progress → Todo → Backlog and reads credentials from the git-ignored `.env`) triages open Renovate PRs on every new session: it approves and squash-merges small, conflict-free, non-major bumps (sensitive components such as k3s, argo-cd, cert-manager, postgres, garage only on patch bumps) and leaves the rest open. When the session context contains `RENOVATE_PRS_TRIAGED`, just report its result briefly (suggest `git pull` if something was merged) and do not redo the triage; review the "Left open" PRs by hand if the user asks (`just pr-list`). Use `git-specialist` for `gh` work.

## Agent & Skill Usage

Use the specialist instead of improvising:

| Task | Use |
|---|---|
| Ansible roles/playbooks | skill `ansible-expert` |
| Docker/compose, CI | agent `docker-expert` / `devops-engineer` |
| Design or change the homelab | agent `homelab-specialist` |
| Anything broken (Proxmox, DNS, VPN, backups, Docker host) | agent `homelab-troubleshooter` |
| Any git / GitHub operation (commits, branches, PRs) | agent `git-specialist` |
| Linux/systemd problems on the control machine | agent `linux-specialist` |
| Project/homelab documentation | Wiki.js (see "Documentation Sync") |
| Open-ended code search | agent `Explore` |

Run independent agent tasks in parallel.

## Documentation Sync (Wiki.js)

The project's reference documentation is the Wiki.js running on the cluster: `https://wiki.<domain>`, pages under `homelab/` (the hub is `homelab/visao-geral`, with `homelab/arquitetura`, `repositorio`, `operacao`, `kubernetes`, `rede-e-tls`, `backup` and `servicos/*`). It replaces the former Obsidian note, which is no longer updated. Consult it when in doubt.

**Whenever a commit closes an implementation** (new/changed role, stack, `just` command, inventory/vault key, architecture or convention), **before committing**, review the related pages and update them so they match the change. Always do this — don't skip it for "small" changes; if nothing needs updating, say so explicitly. Mention in the final report what was updated. If the wiki cannot be reached (no access token), say so and give the text to add. Never put secrets or real values from the encrypted inventory into a page.

## Gotchas

- **Kestra is the homelab's automation center**: every operational procedure, on demand or scheduled, should be a flow in `k8s/kestra/flows/` (uploaded with `just kestra-flows`), with its steps in the wiki. Current flows: `create-app` (prepares an app, no release), `release-app`, `remove-app`, `backup-prune` (weekly retention of the backup buckets), `restore-test` (monthly), `collect-logs`, `health-check`, `alert-failures` (phone notification through a Home Assistant webhook when a homelab flow fails).
- User apps run on the cluster **as Helm charts, and every chart lives in this repo**; app repos only publish images and bump the tag in the chart values here. New single-container apps use the library chart `k8s/charts/app` (see its README), which requires CPU and memory requests and limits. `create-app` builds either an app with a front end (template `go-app-template`) or a backend-only one (`go-api-template`; `frontend: false` in `apps.yaml`, `app-new --backend-only`: no Homepage card or Startpage link). An app with a private repository (`private: true` in `apps.yaml`; `create-app` input, `app-new --private`) gets a sealed `ghcr-pull` secret from the 1Password item "GitHub - GHCR pull" (vault "Homelab | Kestra"; classic token, `read:packages` only). Secrets of other services go under `secrets:` in `apps.yaml` (`VAR: {item, field}` of the vault "Homelab | Kestra", or `VAR: {generate: true}`, kept in the item `app <name>`); they are sealed into `<name>-env`. CALM runs on the cluster (`k8s/calm`, `https://calm.<domain>`). The netuno compose stack is disabled (`calm_enabled: false`): `/opt/stacks/calm` keeps the data as of the migration, which gets no later changes — do not re-enable it or delete it without asking.
- LAN services behind the cluster gateway (Proxmox, AdGuard, Duplicati, Glances, Home Assistant) are declared in `k8s/external/` (see `stacks/CLAUDE.md`).
- DNS names served by the cluster are listed in `cluster_dns_names` (stacks.yml; AdGuard rewrites them to the gateway, added by the `adguard` tag; removing a stale rewrite is manual). Pods resolve the internal domain through AdGuard (CoreDNS override written by the k3s role).
- Wiki.js (`k8s/wikijs`, `https://wiki.<domain>`) is the official documentation: theme, menus and settings live in its database; pages and assets are also synced both ways with the private `homelab-wiki` repo (Git storage), none of it in this repo.
- Argo CD UI: `https://argocd.<domain>`. Its read-only `homepage` account (API token in `vault_homepage_argocd_token`) feeds the Homepage widget; after rebuilding Argo CD generate a new token (`argocd account generate-token --account homepage`), save it in the vault and run `just k8s-homepage`.
- Homepage lives in `k8s/homepage/` (`config/` in plain text; `services.yaml.j2` is sealed by `just k8s-homepage`, run it after editing it or `vault_homepage_vps_links`).
- Cluster TLS: cert-manager issues from an intermediate CA signed by Caddy's root (name-constrained to the homelab domain; the root key stays on netuno). Renew with `just k8s-ca` before 3 years. Rebuilding Caddy's CA or the Sealed Secrets key requires running it again.
- MetalLB range (`k8s/metallb-config`) must stay outside the router's DHCP pool.
- Gateway API CRDs come from K3s; Argo CD installs only Envoy Gateway's own CRDs.

- `just doctor` needs `gum`. The beautiful_output plugin (needs `watchdog`) can hide error details — `just plugin off` when debugging.
- `just init` overwrites `/etc/hosts` with `localhost` + the inventory hosts and regenerates `~/.ssh/servers/homelab.conf`; `just destroy` removes the latter.
- Fixed IPs: `netuno` via cloud-init, `terra` via `ha network update` through the guest agent, both from `shared/hosts.yaml`.
- Deploy order matters: AdGuard (DNS) before the `ha.<domain>` rewrite and Tailscale split-DNS.
- Any structural change (new role/stack, new `just` command, new vault key) requires updating the README and the relevant `CLAUDE.md`.
