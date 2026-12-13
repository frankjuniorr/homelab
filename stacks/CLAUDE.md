# stacks/ — workload layer (docker-compose on netuno)

Deploys the Phase 1 services — plus the first user app (CALM, the early start of the user-apps phase; more user apps will follow here) — as docker-compose stacks on the Docker VM `netuno`, which `infra/` provisions (Docker Engine, `/opt/stacks`, port 53 free, IP forwarding). Read the root `CLAUDE.md` first (commands, conventions, secrets). Run everything from the repo root with `just`.

```
just deploy-stacks → stacks/main.yaml → role docker-stacks → SSH → /opt/stacks/<stack>/
```

## Feature flags (enable/disable a service)

`stacks/group_vars/all/stacks.yml` has one boolean per docker service: `adguard_enabled`, `tailscale_enabled`, `duplicati_enabled`, `glances_enabled`, `atuin_enabled`, `postgres_enabled`, `calm_enabled`, `caddy_enabled`. It is the global switch: when `false` the stack is still rendered, but its container is stopped (never started), its Caddy route is omitted from the `Caddyfile`, it is dropped from `just urls`, and `just doctor` reports it as disabled. To flip: edit the flag, then `just deploy-stacks` (Caddy needs the re-render). New docker services must add their `<name>_enabled` flag, the `enabled:` entry in `docker_stacks`, and `{% if <name>_enabled | bool %}` around their Caddy block and `just urls` line.

## Layout

- `main.yaml` — one `docker-stacks` role run per stack (`stack_name`), tags `docker-stacks` + the stack name. Order: adguard → tailscale → duplicati → glances → atuin → postgres → calm → caddy.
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
| `caddy` | Reverse proxy, host network, 80/443. `https://{proxmox,adguard,duplicati,glances,atuin,calm,ha}.<domain>` (routes for disabled services are omitted by the Caddyfile template) with certificates from Caddy's **internal CA** (`tls internal`). The `Caddyfile` is a `managed_templates` entry (re-rendered every run; Caddy restarts on change). `data/` holds the CA root key — it is covered by the Duplicati backup. |
| `glances` | Quick host/container monitor (web UI, `-w`). Image `nicolargo/glances:<ver>-full`; `pid: host`, Docker socket `:ro`; port bound to `127.0.0.1:61208` and exposed only via Caddy (`https://glances.<domain>`). No auth by default — keep it LAN-only. No vault secrets. |
| `atuin` | Shell-history sync server (`ghcr.io/atuinsh/atuin`, `command: start`), SQLite in `config/atuin.db` (no Postgres), port bound to `127.0.0.1:8888`, exposed via Caddy at `https://atuin.<domain>` (the client sends the account password, so TLS stays in front). History is end-to-end encrypted client-side. The image runs as uid/gid 1000, so the stack sets `data_owner: "1000"` (the role chowns the data dirs). `atuin_open_registration` is `false`: set it to `true` temporarily to register another client, then back to `false`. Client: `sync_address = "https://atuin.<domain>"` in `~/.config/atuin/config.toml` (managed in the dotfiles repo), `atuin register`/`atuin login -u <user> -k <key>`; the user, password and encryption key are in 1Password ("Homelab | Local", item "Atuin sync server"). Without the key the synced history cannot be decrypted; the SQLite file is covered by the Duplicati job (live file; acceptable for a low-write, re-syncable history — clients keep their own copy). |
| `postgres` | Central PostgreSQL for the apps on the Kubernetes cluster (`postgres_image_version`; majors disabled in Renovate — they need a dump/restore). Published on `netuno_ip:5432`; the managed `conf/pg_hba.conf` accepts only the cluster nodes (`groups['k8s_hosts']`), each app user on its own database (SCRAM), plus the stack's compose network; anything else (superuser from the LAN included) is rejected before authentication. The port itself is open on the LAN and traffic is not TLS-encrypted. `postgres-maint` creates missing roles/databases from `postgres_app_databases` and applies their passwords at start, then dumps daily at `postgres_dump_time` (02:30) into `backup/` (`<db>-YYYYMMDD.dump`, `globals-YYYYMMDD.sql`; `postgres_dump_keep` = 7). New app: add it to `postgres_app_databases`, `<NAME>_DB_PASSWORD` to the stack `env` and `required_vars`, the password to the vault. Restore: `sudo cat backup/<db>-<date>.dump \| sudo docker exec -i postgres pg_restore -U postgres -d <db> --clean --if-exists --exit-on-error` (with the app stopped; on a new server deploy the stack first, it recreates roles and databases). `just doctor` alerts when a dump is older than 26 h. The superuser password is only applied when the data directory is created: to rotate it, run `\password postgres` inside the container first, then update the vault and redeploy. No app uses it yet (Atuin is still on SQLite). |
| `duplicati` | Enabled. `lscr.io/linuxserver/duplicati`, runs as root (reads every stack's data); `/opt/stacks` mounted read-only at `/source`. UI bound to `127.0.0.1:8200`, exposed via Caddy at `https://duplicati.<domain>` (`DUPLICATI__WEBSERVICE_ALLOWED_HOSTNAMES` lists that name + `duplicati` for the Homepage check). UI password and settings-encryption key from the vault. The **job is created by hand** — see "Duplicati job runbook" below. Does NOT take consistent DB dumps — each database stack dumps into a folder it reads (CALM: `calm/backup`, PostgreSQL: `postgres/backup`). |
| `calm` | **User app** (collections catalog; early start of the user-apps phase). Images `ghcr.io/frankjuniorr/calm-api` / `calm-web`, one shared `calm_image_version` (Renovate tracks calm-api; CI releases both together). `api`: :8080, uid 10001, SQLite `data/calm.db` + `data/media/`, built-in `/healthz` healthcheck, reachable only on the **internal network** (alias `api`, no published port) plus an outbound-only `egress` network (Discogs/Apify/Spotify lookups, caching remote images), `no-new-privileges`; optional `CALM_DISCOGS_TOKEN`/`CALM_APIFY_TOKEN` from `vault_calm_discogs_token`/`vault_calm_apify_token` (empty by default, not required). Spotify (optional): credentials are typed in the app UI (stored in `calm.db`) or passed as `CALM_SPOTIFY_CLIENT_ID`/`CALM_SPOTIFY_CLIENT_SECRET` from `vault_calm_spotify_client_id`/`vault_calm_spotify_client_secret` (empty by default). `web`: unprivileged nginx on :8080 proxying to `http://api:8080`, bound to `127.0.0.1:8090` (`calm_ui_port`), starts after api is healthy, exposed via Caddy at `https://calm.<domain>` (`request_body max_size 64MB` for uploads). `dump` (`keinos/sqlite3`, `calm_sqlite_image_version`, uid 10001, no network): every day after `calm_dump_time` (02:30) it runs `sqlite3 /data/calm.db ".backup ..."` into `backup/calm-YYYYMMDD.db` (temp file + rename) when today's dump is missing, keeping the last `calm_dump_keep` (7). Idempotent across restarts; logs in `docker logs calm-dump`. `data_owner: "10001"`. Duplicati backs up the whole `calm/` dir: `calm/backup` (the consistent dump — **primary restore source**) + `calm/data/media` + the live `calm.db`/`-wal`/`-shm` as a **fallback only** (a file-by-file copy of a WAL database may be inconsistent; it exists in case the dump sidecar fails silently). `just doctor` alerts when the newest dump is older than 26 h. |

## Homepage (on the cluster)

Homepage is no longer a stack: it runs on Kubernetes (`k8s/homepage/`, `https://homepage.<domain>`). Cards have no Docker state/CPU/RAM (no socket): status comes from `ping`/`siteMonitor`, the header shows cluster/node usage (Kubernetes widget) and netuno's via Glances. `services.yaml` and tokens are SealedSecrets generated by `stacks/k8s-homepage.yaml` (`just k8s-homepage`, then commit); VPS links come from `vault_homepage_vps_links` (`{name, href, icon}` + optional `description`, `monitor: false`, `widget`), the Proxmox widget token from `~/.config/homelab-iac/homepage_proxmox_token` and the optional Home Assistant one from `vault_homepage_ha_token`. The `adguard` tag also runs the `adguard-rewrites` role (`cluster_dns_names` → `cluster_gateway_ip`).

## Vault keys (`stacks/group_vars/all/vault.yml`)

`vault_adguard_admin_password` (reference copy), `vault_adguard_admin_password_hash` (bcrypt, used by AdGuard), `vault_tailscale_authkey`, `vault_duplicati_ui_password`, `vault_duplicati_settings_key`, `vault_homepage_vps_links` (list of `{name, href, icon}` shown in Homepage), optional `vault_calm_discogs_token` / `vault_calm_apify_token` / `vault_calm_spotify_client_id` / `vault_calm_spotify_client_secret` (CALM integrations; empty when absent), `vault_postgres_superuser_password` / `vault_postgres_atuin_password`. Edit with `just secrets-edit stacks`.

## Duplicati job runbook (manual, in the UI)

Backup window: CALM and PostgreSQL dumps **02:30** → Proxmox vzdump **03:00** (whole VMs, local storage, keeps 3 daily) → Duplicati **04:00** (stack data, off-site). The job lives in Duplicati's own config DB (`duplicati/data`), not in this repo.

1. Open `https://duplicati.<domain>` and log in with `vault_duplicati_ui_password` (`just secrets-view stacks`; also keep it in 1Password).
2. **Add backup → Configure a new backup.** Name: `netuno-stacks`. Encryption: **AES-256 (built-in)**; generate a long passphrase and **save it in 1Password first** ("Homelab | Local", e.g. item "Duplicati — netuno-stacks"). Without it the backup is unrecoverable. Also store the settings key (`vault_duplicati_settings_key`) there.
3. **Destination: Google Drive.** Storage type "Google Drive", folder e.g. `homelab/duplicati/netuno-stacks`; click **AuthID → "Use OAuth"**, sign in, paste the AuthID token back, then **Test connection**.
4. **Source data:** `/source/` (= `/opt/stacks`, read-only). Add these **exclude filters** ("Exclude files"/regex as needed):
   - `/source/duplicati/` — Duplicati's own config/local DB (meaningless to back up into itself).
   - `/source/postgres/data/` — live database files, not consistent when copied; `postgres/backup/` has the dumps.
   - Optional: `/source/glances/` (nothing stateful).
   Keep `caddy/data/` (internal CA root key), `adguard/`, `tailscale/state/`, `atuin/` and **all of `calm/`**: `calm/backup/` (consistent dumps), `calm/data/media/` and the live `calm/data/calm.db` + `-wal` + `-shm` (fallback, see restore order below).
   **CALM restore order:** (1) the newest `calm/backup/calm-<date>.db` → copy it to `data/calm.db` (with the stack stopped and no `-wal`/`-shm` left behind); (2) only if no valid dump exists, restore `calm/data/calm.db` **together with** its `-wal`/`-shm` from the same version and run `PRAGMA integrity_check;` before using it.
5. **Schedule:** daily at **04:00** (after the 02:30 dump and the 03:00 vzdump).
6. **Options:** retention **"Smart backup retention"** (or custom `7D:1D,4W:1W,12M:1M`); remote volume size 50 MB (default is fine); advanced option `--backup-test-samples=3` (verifies samples after every run). Save.
7. **Run now** once and check the log (no warnings about locked/changing files under `calm/data`).
8. **Real restore test** (do not skip): Restore → pick the latest version → restore `calm/backup/calm-<date>.db` and one other folder (e.g. `caddy/data`) to `/backups/restore-test/` (container path; host `/opt/stacks/duplicati/backups/restore-test`) → on netuno run `sqlite3 <file> "PRAGMA integrity_check;"` (or `docker run --rm -v <dir>:/r keinos/sqlite3:<ver> sqlite3 /r/<file> "PRAGMA integrity_check;"`) and expect `ok`. Delete the restore-test folder afterwards. Restore-test findings (2026-12-09): tick **"Restore read/write permissions"** in the restore options, otherwise files come back as `root` with default modes (e.g. Caddy's `root.key`, 0600 originally, came back 0644) — after a real recovery also `chown` each stack's data to its `data_owner`; the stack role does this on the next deploy. Restoring `calm.db` **alone** loses everything still in the `-wal` (a restored copy showed the old items but none of the post-migration lists), so for CALM restore the dump or `calm.db` + `-wal` + `-shm` together.
9. Export the job config (**Export → To file**, with passwords encrypted) and keep it in 1Password next to the passphrase.

## Ordering rule — DNS first

Deploy AdGuard **before** relying on `ha.<domain>` and the Tailscale split-DNS. Don't decommission any old DNS until the new one has run stable for a few days.

## Manual steps (cannot be automated)

1. Router: set the DHCP DNS → `192.168.1.51` (netuno), keeping a secondary DNS as contingency. (`terra` gets its fixed IP `192.168.1.54` from the infra layer; no DHCP reservation needed.)
2. Tailscale admin console: create the auth key, approve the subnet route, disable key expiry for `homelab-router`, add split-DNS (custom nameserver = AdGuard IP, restricted to the domain), ACLs. Test from mobile data.
3. Trust the Caddy root CA: the control machine gets it from `just trust-ca` (run by `just init`/`just deploy`, script `scripts/trust-caddy-ca.sh`); on other clients (phone, other PCs): copy `/opt/stacks/caddy/data/caddy/pki/authorities/local/root.crt` from netuno and install it as a trusted root. Without it, browsers warn.
4. Home Assistant `trusted_proxies` is NOT manual: the infra layer applies it (`just deploy-ha-config`; HA ≥ 2026.11 keeps it in `.storage/http`, not in YAML).
5. AdGuard already running? The seed is written only once: in the UI (Filters → DNS rewrites) set `*.<domain>` → netuno IP.
6. Duplicati UI: create the Google Drive job and run a real restore test — follow the runbook below.

## Adding a service behind Caddy

Add a site block to `templates/caddy/Caddyfile.j2` (`<name>.{{ homelab_domain }}` + `tls internal` + `reverse_proxy`) and re-run `just deploy-stacks caddy`; the `*.<domain>` wildcard rewrite in AdGuard already resolves the new name.

## Adding a stack

Add an entry to `docker_stacks` (+ image version var) → `roles/docker-stacks/templates/<name>/compose.yaml.j2` → a role run with tags `[docker-stacks, <name>]` in `main.yaml` → a `customManagers` entry in the root `renovate.json` → update this file and the README.
