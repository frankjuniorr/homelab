# stacks/ — workload layer (docker-compose on netuno)

Deploys the Phase 1 services as docker-compose stacks on the Docker VM `netuno`, which `infra/` provisions (Docker Engine, `/opt/stacks`, port 53 free, IP forwarding). Read the root `CLAUDE.md` first (commands, conventions, secrets). Run everything from the repo root with `just`.

```
just deploy-stacks → stacks/main.yaml → role docker-stacks → SSH → /opt/stacks/<stack>/
```

## Feature flags (enable/disable a service)

`stacks/group_vars/all/stacks.yml` has one boolean per docker service: `adguard_enabled`, `tailscale_enabled`, `duplicati_enabled`, `glances_enabled`, `homepage_enabled`, `atuin_enabled`, `caddy_enabled`. It is the global switch: when `false` the stack is still rendered, but its container is stopped (never started), its Caddy route is omitted from the `Caddyfile`, it is dropped from `just urls`, and `just doctor` reports it as disabled. To flip: edit the flag, then `just deploy-stacks` (Caddy needs the re-render). New docker services must add their `<name>_enabled` flag, the `enabled:` entry in `docker_stacks`, and `{% if <name>_enabled | bool %}` around their Caddy block and `just urls` line.

## Layout

- `main.yaml` — one `docker-stacks` role run per stack (`stack_name`), tags `docker-stacks` + the stack name. Order: adguard → tailscale → duplicati → glances → homepage → atuin → caddy.
- `group_vars/all/stacks.yml` — source of truth: `docker_stacks` list (dirs, required vars, env, seed templates), pinned image versions (Renovate-tracked), `haos_ip` (derived from `shared/hosts.yaml`).
- `group_vars/all/vars.yml` — domain (`homelab_domain`, internal; there is no public domain).
- `group_vars/all/vault.yml` — encrypted stack secrets.
- `roles/docker-stacks/` — generic role: asserts required secrets, creates `/opt/stacks/<name>/` + data dirs, renders `compose.yaml` and `.env` (0600, `no_log`), renders seed configs only when missing (`force: false`), runs `community.docker.docker_compose_v2`.
- Inventory: `../shared/hosts.yaml` (play targets the `docker_hosts` group).

## Stacks

| Stack | Notes |
|---|---|
| `adguard` | Host network, DNS on 53, UI on 3000. Seed `AdGuardHome.yaml` (admin + rewrite `*.<domain>` → `netuno_ip`, where Caddy answers) is written once; afterwards the UI owns it. |
| `tailscale` | Subnet Router `homelab-router` advertising `192.168.1.0/24`, tag `tag:homelab`. Requires `vault_tailscale_authkey` (the play asserts it is non-empty). |
| `caddy` | Reverse proxy, host network, 80/443. `https://{proxmox,adguard,glances,homepage,atuin,ha}.<domain>` (routes for disabled services are omitted by the Caddyfile template) with certificates from Caddy's **internal CA** (`tls internal`). The `Caddyfile` is a `managed_templates` entry (re-rendered every run; Caddy restarts on change). `data/` holds the CA root key — it is covered by the Duplicati backup. |
| `glances` | Quick host/container monitor (web UI, `-w`). Image `nicolargo/glances:<ver>-full`; `pid: host`, Docker socket `:ro`; port bound to `127.0.0.1:61208` and exposed only via Caddy (`https://glances.<domain>`). No auth by default — keep it LAN-only. No vault secrets. |
| `homepage` | Start page (`ghcr.io/gethomepage/homepage`), port bound to `127.0.0.1:3001` (3000 is AdGuard's), exposed via Caddy at `https://homepage.<domain>`. `HOMEPAGE_ALLOWED_HOSTS` is set to that host (required). `config/services.yaml` and `settings.yaml` are `managed_templates` (re-rendered every run, container restarts on change); links to services behind a disabled flag are omitted. Cards show status dots (`ping`/`siteMonitor`), Docker state/CPU/RAM (`docker.sock` mounted `:ro`, `docker.yaml`) and live widgets: AdGuard (password via `HOMEPAGE_VAR_ADGUARD_PASSWORD` from the vault, so it never lands in the YAML) and Glances (reached at `http://glances:61208` over the external `glances_default` network, so the Glances stack must be deployed first). `widgets.yaml` has greeting, date/time, host resources, weather (`homepage_weather_*` vars) and search. Optional widgets switch on when the keys exist in the vault: Proxmox (read-only API token `homepage@pve!homepage`, created by the infra layer at the first deploy and read from `~/.config/homelab-iac/homepage_proxmox_token`, with `vault_homepage_proxmox_token_secret` as fallback) and Home Assistant (`vault_homepage_ha_token`, a long-lived token). The router shortcut uses `router_ip`; the **Hostinger VPS links live in the vault** (`vault_homepage_vps_links`) so the public repo does not expose the VPS hostnames. Each entry takes optional `description`, `monitor: false` (hide the status dot, e.g. sites behind a login/bot protection) and `widget: {...}` (FreshRSS uses one with its API password, from the 1Password item in "Homelab | Public"). |
| `atuin` | Shell-history sync server (`ghcr.io/atuinsh/atuin`, `command: start`), SQLite in `config/atuin.db` (no Postgres), port bound to `127.0.0.1:8888`, exposed via Caddy at `https://atuin.<domain>` (the client sends the account password, so TLS stays in front). History is end-to-end encrypted client-side. The image runs as uid/gid 1000, so the stack sets `data_owner: "1000"` (the role chowns the data dirs). `atuin_open_registration` is `false`: set it to `true` temporarily to register another client, then back to `false`. Client: `sync_address = "https://atuin.<domain>"` in `~/.config/atuin/config.toml` (managed in the dotfiles repo), `atuin register`/`atuin login -u <user> -k <key>`; the user, password and encryption key are in 1Password ("Homelab | Local", item "Atuin sync server"). Without the key the synced history cannot be decrypted; the SQLite file is covered by the Duplicati backup once enabled. |
| `duplicati` | **Disabled for now** (`duplicati_enabled: false`; see Feature flags — enable it before Phase 2). UI on 8200; `/opt/stacks` mounted read-only as source. Does NOT take consistent DB dumps — dump databases to a folder it reads (Phase 2). |

## Vault keys (`stacks/group_vars/all/vault.yml`)

`vault_adguard_admin_password` (reference copy), `vault_adguard_admin_password_hash` (bcrypt, used by AdGuard), `vault_tailscale_authkey`, `vault_duplicati_ui_password`, `vault_duplicati_settings_key`, `vault_homepage_vps_links` (list of `{name, href, icon}` shown in Homepage). Edit with `just secrets-edit stacks`.

## Ordering rule — DNS first

Deploy AdGuard **before** relying on `ha.<domain>` and the Tailscale split-DNS. Don't decommission any old DNS until the new one has run stable for a few days.

## Manual steps (cannot be automated)

1. Router: set the DHCP DNS → `192.168.1.51` (netuno), keeping a secondary DNS as contingency. (`terra` gets its fixed IP `192.168.1.54` from the infra layer; no DHCP reservation needed.)
2. Tailscale admin console: create the auth key, approve the subnet route, disable key expiry for `homelab-router`, add split-DNS (custom nameserver = AdGuard IP, restricted to the domain), ACLs. Test from mobile data.
3. Trust the Caddy root CA: the control machine gets it from `just trust-ca` (run by `just init`/`just deploy`, script `scripts/trust-caddy-ca.sh`); on other clients (phone, other PCs): copy `/opt/stacks/caddy/data/caddy/pki/authorities/local/root.crt` from netuno and install it as a trusted root. Without it, browsers warn.
4. Home Assistant `trusted_proxies` is NOT manual: the infra layer applies it (`just deploy-ha-config`; HA ≥ 2026.11 keeps it in `.storage/http`, not in YAML).
5. AdGuard already running? The seed is written only once: in the UI (Filters → DNS rewrites) set `*.<domain>` → netuno IP.
6. Duplicati UI: create the Google Drive job (AES-256; passphrase in the password manager), then run a real restore test.

## Adding a service behind Caddy

Add a site block to `templates/caddy/Caddyfile.j2` (`<name>.{{ homelab_domain }}` + `tls internal` + `reverse_proxy`) and re-run `just deploy-stacks caddy`; the `*.<domain>` wildcard rewrite in AdGuard already resolves the new name.

## Adding a stack

Add an entry to `docker_stacks` (+ image version var) → `roles/docker-stacks/templates/<name>/compose.yaml.j2` → a role run with tags `[docker-stacks, <name>]` in `main.yaml` → a `customManagers` entry in the root `renovate.json` → update this file and the README.
