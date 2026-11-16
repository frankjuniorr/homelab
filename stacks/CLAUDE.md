# stacks/ — workload layer (docker-compose on netuno)

Deploys the Phase 1 services as docker-compose stacks on the Docker VM `netuno`, which `infra/` provisions (Docker Engine, `/opt/stacks`, port 53 free, IP forwarding). Read the root `CLAUDE.md` first (commands, conventions, secrets). Run everything from the repo root with `just`.

```
just deploy-stacks → stacks/main.yaml → role docker-stacks → SSH → /opt/stacks/<stack>/
```

## Layout

- `main.yaml` — one `docker-stacks` role run per stack (`stack_name`), tags `docker-stacks` + the stack name. Order: adguard → tailscale → duplicati.
- `group_vars/all/stacks.yml` — source of truth: `docker_stacks` list (dirs, required vars, env, seed templates), pinned image versions (Renovate-tracked), `haos_ip` (derived from `shared/hosts.yaml`).
- `group_vars/all/vars.yml` — domain (`homelab_domain`).
- `group_vars/all/vault.yml` — encrypted stack secrets.
- `roles/docker-stacks/` — generic role: asserts required secrets, creates `/opt/stacks/<name>/` + data dirs, renders `compose.yaml` and `.env` (0600, `no_log`), renders seed configs only when missing (`force: false`), runs `community.docker.docker_compose_v2`.
- Inventory: `../shared/hosts.yaml` (play targets the `docker_hosts` group).

## Stacks

| Stack | Notes |
|---|---|
| `adguard` | Host network, DNS on 53, UI on 3000. Seed `AdGuardHome.yaml` (admin + rewrites `*.<domain>` → gateway IP, `ha.<domain>` → `haos_ip`) is written once; afterwards the UI owns it. |
| `tailscale` | Subnet Router `homelab-router` advertising `192.168.1.0/24`, tag `tag:homelab`. Requires `vault_tailscale_authkey` (the play asserts it is non-empty). |
| `duplicati` | UI on 8200; `/opt/stacks` mounted read-only as source. Does NOT take consistent DB dumps — dump databases to a folder it reads (Phase 2). |

## Vault keys (`stacks/group_vars/all/vault.yml`)

`vault_adguard_admin_password` (reference copy), `vault_adguard_admin_password_hash` (bcrypt, used by AdGuard), `vault_tailscale_authkey`, `vault_duplicati_ui_password`, `vault_duplicati_settings_key`. Edit with `just secrets-edit stacks`.

## Ordering rule — DNS first

Deploy AdGuard **before** relying on `ha.<domain>` and the Tailscale split-DNS. Don't decommission any old DNS until the new one has run stable for a few days.

## Manual steps (cannot be automated)

1. Router: set the DHCP DNS → `192.168.1.51` (netuno), keeping a secondary DNS as contingency. (`terra` gets its fixed IP `192.168.1.54` from the infra layer; no DHCP reservation needed.)
2. Tailscale admin console: create the auth key, approve the subnet route, disable key expiry for `homelab-router`, add split-DNS (custom nameserver = AdGuard IP, restricted to the domain), ACLs. Test from mobile data.
3. Duplicati UI: create the Google Drive job (AES-256; passphrase in the password manager), then run a real restore test.

## Adding a stack

Add an entry to `docker_stacks` (+ image version var) → `roles/docker-stacks/templates/<name>/compose.yaml.j2` → a role run with tags `[docker-stacks, <name>]` in `main.yaml` → a `customManagers` entry in the root `renovate.json` → update this file and the README.
