# stacks/ — workload layer (docker-compose on netuno)

Deploys the Phase 1 services — plus Garage (object storage for the cluster apps) and the first user app (CALM, the early start of the user-apps phase; more user apps will follow here) — as docker-compose stacks on the Docker VM `netuno`, which `infra/` provisions (Docker Engine, `/opt/stacks`, port 53 free, IP forwarding). Read the root `CLAUDE.md` first (commands, conventions, secrets). Run everything from the repo root with `just`.

```
just deploy-stacks → stacks/main.yaml → role docker-stacks → SSH → /opt/stacks/<stack>/
```

## Feature flags (enable/disable a service)

`stacks/group_vars/all/stacks.yml` has one boolean per docker service: `adguard_enabled`, `tailscale_enabled`, `duplicati_enabled`, `glances_enabled`, `postgres_enabled`, `garage_enabled`, `calm_enabled`, `caddy_enabled`. It is the global switch: when `false` the stack is still rendered, but its container is stopped (never started), its Caddy route is omitted from the `Caddyfile`, it is dropped from `just urls`, and `just doctor` reports it as disabled. To flip: edit the flag, then `just deploy-stacks` (Caddy needs the re-render). New docker services must add their `<name>_enabled` flag, the `enabled:` entry in `docker_stacks`, and `{% if <name>_enabled | bool %}` around their Caddy block and `just urls` line.

## Layout

- `main.yaml` — one `docker-stacks` role run per stack (`stack_name`), tags `docker-stacks` + the stack name. Order: adguard → tailscale → duplicati → glances → postgres → garage → calm → caddy → backup (role `restic-backup`).
- `group_vars/all/stacks.yml` — source of truth: `docker_stacks` list (dirs, required vars, env, seed templates), pinned image versions (Renovate-tracked), `haos_ip` (derived from `shared/hosts.yaml`).
- `group_vars/all/vars.yml` — domain (`homelab_domain`, internal; there is no public domain).
- `group_vars/all/vault.yml` — encrypted stack secrets.
- `roles/docker-stacks/` — generic role: asserts required secrets, creates `/opt/stacks/<name>/` + data dirs, renders `compose.yaml` and `.env` (0600, `no_log`), renders seed configs only when missing (`force: false`), runs `community.docker.docker_compose_v2`. A stack with a `firewall` entry (`port` or `ports`, `sources`) also gets `/usr/local/sbin/<name>-port-firewall` + a systemd unit, applied before the container starts.
- Inventory: `../shared/hosts.yaml` (play targets the `docker_hosts` group).

## Stacks

| Stack | Notes |
|---|---|
| `adguard` | Host network, DNS on 53, UI on 3000. Seed `AdGuardHome.yaml` (admin + rewrite `*.<domain>` → `cluster_gateway_ip`) is written once; afterwards the UI owns it, except the wildcard, which the `adguard` tag keeps on the gateway. |
| `tailscale` | Subnet Router `homelab-router` advertising `192.168.1.0/24`, tag `tag:homelab`. Requires `vault_tailscale_authkey` (the play asserts it is non-empty). |
| `caddy` | **Disabled** (`caddy_enabled: false`): the cluster gateway serves every `*.<domain>` name (see "Services outside the cluster"); the code goes away in a later step. Keep `/opt/stacks/caddy/data`: it holds the root CA (`just k8s-ca`, `just trust-ca` and `just k8s-homepage` read it). If re-enabled: reverse proxy, host network, 80/443. `https://{proxmox,adguard,duplicati,glances,calm,ha}.<domain>` (routes for disabled services are omitted by the Caddyfile template) with certificates from Caddy's **internal CA** (`tls internal`). The `Caddyfile` is a `managed_templates` entry (re-rendered every run; Caddy restarts on change). `data/` holds the CA root key — it is covered by the Duplicati backup. |
| `glances` | Quick host/container monitor (web UI, `-w`). Image `nicolargo/glances:<ver>-full`; `pid: host`, Docker socket `:ro`; port on `127.0.0.1:61208` (Caddy, `https://glances.<domain>`) and on `netuno_ip:61208` for the cluster gateway, where `glances-port-firewall.service` lets only the cluster nodes in (same mechanism as `garage`). No auth by default — never drop that rule. No vault secrets. |
| `postgres` | Central PostgreSQL for the apps on the Kubernetes cluster (`postgres_image_version`; majors disabled in Renovate — they need a dump/restore). Published on `netuno_ip:5432`; the managed `conf/pg_hba.conf` accepts only the cluster nodes (`groups['k8s_hosts']`), each user only on the database with its own name (`sameuser`, SCRAM), and the `provisioner` role only on `postgres`; the superuser is rejected from the nodes; plus the stack's compose network; anything else (superuser from the LAN included) is rejected before authentication. The port itself is open on the LAN and traffic is not TLS-encrypted. `postgres-maint` creates missing roles/databases from `postgres_app_databases` and applies their passwords at start, then dumps **every** database daily at `postgres_dump_time` (02:30; one without a dump is dumped at once) into `backup/` (`<db>-YYYYMMDD.dump`, `globals-YYYYMMDD.sql`; `postgres_dump_keep` = 7). New app: add it to `postgres_app_databases`, `<NAME>_DB_PASSWORD` to the stack `env` and `required_vars`, the password to the vault. Or without a redeploy, over SQL as `provisioner` (`vault_postgres_provisioner_password`; `CREATEDB` + `CREATEROLE`, no superuser, no access to the roles it did not create): the statements are at the top of the compose template. Such a database lives only on the server: after a rebuild, recreate it the same way (or from the `globals` dump) before restoring. Restore: `sudo cat backup/<db>-<date>.dump \| sudo docker exec -i postgres pg_restore -U postgres -d <db> --clean --if-exists --exit-on-error` (with the app stopped; on a new server deploy the stack first, it recreates roles and databases). `just doctor` alerts when a dump is older than 26 h. The superuser password is only applied when the data directory is created: to rotate it, run `\password postgres` inside the container first, then update the vault and redeploy. Used by Atuin, CALM and Wiki.js (all on the cluster). |
| `garage` | S3 object storage for the CALM pictures (app on the Kubernetes cluster, see "CALM (on the cluster)"). Single node, `replication_factor` 1, `dxflrs/garage` (`garage_image_version`; majors disabled in Renovate). `server --single-node --default-bucket` creates the layout, the access key and the bucket `garage_bucket` (`calm`) from the vault; safe on every start. S3 API on `netuno_ip:3900`, region `garage`, path-style, plain HTTP; no Caddy route. Admin API on `netuno_ip:3903` (`[admin]`, token `vault_garage_admin_token` as `GARAGE_ADMIN_TOKEN`; same firewall), used by the Garage Console; RPC on loopback. The S3 API is also published through the cluster gateway as `https://s3.<domain>` (`k8s/external/s3.yaml`, signed requests only), for temporary links. Uid `garage_uid` (10002), read-only root filesystem, all capabilities dropped. **Access:** Garage has no IP allowlist, so host rules in the `raw` table (`garage-port-firewall.service`, from `firewall.sources` = `groups['k8s_hosts']`) drop every other source before Docker's DNAT, including this host and tailnet clients; `just doctor` alerts when the rules are missing. A temporary client (e.g. `rclone` from netuno) joins the compose network instead (`--network garage_default`, endpoint `http://garage:3900`). Changing the node list: `just deploy-stacks garage`. The rules are applied at boot before Docker, but Docker starts even if the unit fails (netuno also serves DNS). **Backup:** `garage-backup` (`rclone/rclone`) mirrors **every bucket** daily at `garage_backup_time` (02:30) into `backup/<bucket>/`, with its own read-only key (`vault_garage_backup_access_key`, `homelab-backup` in Garage). The host timer `garage-backup-grant` (hourly, `tasks/garage-backup.yml`) grants that key read on each bucket and writes `backup/buckets.txt`. Deleted or overwritten objects go to `backup/deleted/<date>/` (`_<bucket>/` inside it for buckets other than `calm`) for `garage_backup_keep_days` (30). An empty bucket never empties its mirror (for `calm` the run fails). `backup/last-success` is touched only when every bucket was mirrored; it is not when the list is older than 3 h, or a bucket is named `deleted`, `last-success` or `buckets.txt` or has no global alias. `just doctor` and restic alert after 26 h. The mirror of a deleted bucket stays until removed by hand. **Public bucket:** `garage_assets_bucket` (`assets`) is served anonymously and read-only by the web endpoint (`netuno_ip:3902`, `[s3_web]`, same firewall), published as `https://assets.<domain>/<file>` (`k8s/external/assets.yaml`); it holds images the apps load by URL, such as the homelab logo — never anything private. Upload or replace with `just upload-asset <file|directory> [name]` (the name may include folders). The `homelab-branding/` prefix holds the visual identity (logo variations, wallpapers). The bucket and its upload key are created by the role (`tasks/garage-assets.yml`; the key lives only in Garage) and mirrored like every bucket into `backup/assets/`. **Rotating the key:** Garage refuses to start if the secret of an existing key ID changes, so replace both ID and secret, redeploy, then remove the old key, which stays valid until then: `sudo docker exec garage /garage key delete <old-id> --yes`. |
| `duplicati` | **Disabled** (`duplicati_enabled: false`) since 2026-12-24: restic (role `restic-backup`) does the off-site copy. The job, its config and the Google Drive copy are kept; to resume, set the flag back and `just deploy-stacks duplicati`. `lscr.io/linuxserver/duplicati`, runs as root (reads every stack's data); `/opt/stacks` mounted read-only at `/source`. UI on `127.0.0.1:8200` and on `netuno_ip:8200` (cluster nodes only, `duplicati-port-firewall.service`), exposed via Caddy at `https://duplicati.<domain>` (`DUPLICATI__WEBSERVICE_ALLOWED_HOSTNAMES` lists that name + `duplicati` for the Homepage check). UI password and settings-encryption key from the vault. The **job is created by hand** — see "Duplicati job runbook" below. Does NOT take consistent DB dumps — each database stack dumps into a folder it reads (CALM: `calm/backup`, PostgreSQL: `postgres/backup`, Garage: `garage/backup`). |
| `calm` | **Disabled** (`calm_enabled: false`): CALM moved to the cluster, see "CALM (on the cluster)". The containers stay stopped, `/opt/stacks/calm` keeps the data as of the migration and Duplicati still backs it up; the description below is what the stack does if re-enabled. Images `ghcr.io/frankjuniorr/calm-api` / `calm-web`, one shared `calm_image_version` (Renovate tracks calm-api; CI releases both together). `api`: :8080, uid 10001, SQLite `data/calm.db` + `data/media/`, built-in `/healthz` healthcheck, reachable only on the **internal network** (alias `api`, no published port) plus an outbound-only `egress` network (Discogs/Apify/Spotify lookups, caching remote images), `no-new-privileges`; optional `CALM_DISCOGS_TOKEN`/`CALM_APIFY_TOKEN` from `vault_calm_discogs_token`/`vault_calm_apify_token` (empty by default, not required). Spotify (optional): credentials are typed in the app UI (stored in `calm.db`) or passed as `CALM_SPOTIFY_CLIENT_ID`/`CALM_SPOTIFY_CLIENT_SECRET` from `vault_calm_spotify_client_id`/`vault_calm_spotify_client_secret` (empty by default). `web`: unprivileged nginx on :8080 proxying to `http://api:8080`, bound to `127.0.0.1:8090` (`calm_ui_port`), starts after api is healthy, exposed via Caddy at `https://calm.<domain>` (`request_body max_size 64MB` for uploads). `dump` (`keinos/sqlite3`, `calm_sqlite_image_version`, uid 10001, no network): every day after `calm_dump_time` (02:30) it runs `sqlite3 /data/calm.db ".backup ..."` into `backup/calm-YYYYMMDD.db` (temp file + rename) when today's dump is missing, keeping the last `calm_dump_keep` (7). Idempotent across restarts; logs in `docker logs calm-dump`. `data_owner: "10001"`. Duplicati backs up the whole `calm/` dir: `calm/backup` (the consistent dump — **primary restore source**) + `calm/data/media` + the live `calm.db`/`-wal`/`-shm` as a **fallback only** (a file-by-file copy of a WAL database may be inconsistent; it exists in case the dump sidecar fails silently). `just doctor` alerts when the newest dump is older than 26 h. |

## Homepage (on the cluster)

Homepage is no longer a stack: it runs on Kubernetes (`k8s/homepage/`, `https://homepage.<domain>`). Cards have no Docker state/CPU/RAM (no socket): status comes from `ping`/`siteMonitor`, the header shows cluster/node usage (Kubernetes widget) and netuno's via Glances. `services.yaml` and tokens are SealedSecrets generated by `stacks/k8s-homepage.yaml` (`just k8s-homepage`, then commit); VPS links come from `vault_homepage_vps_links` (`{name, href, icon}` + optional `description`, `monitor: false`, `widget`), the Proxmox widget token from `~/.config/homelab-iac/homepage_proxmox_token` the optional Home Assistant one from `vault_homepage_ha_token` and the Argo CD one from `vault_homepage_argocd_token`. A `Cluster` group shows the status of what runs on Kubernetes (`namespace` + `app` + `podSelector`; without `app` nothing is drawn); add new cluster apps there. The `adguard` tag also runs the `adguard-rewrites` role (`cluster_dns_names` → `cluster_gateway_ip`, and through the same API `adguard_ratelimit` = 0 and `adguard_private_ptr_resolvers` = false: the default limit of 20 queries/s is shared by the whole LAN /24 and dropped queries).

## Services outside the cluster (gateway routes)

`k8s/external/` (Argo CD app `k8s/apps/external.yaml`, namespace `external`) has one Envoy Gateway `Backend` + `HTTPRoute` per LAN service: `proxmox` (HTTPS, certificate not verified), `adguard`, `duplicati`, `glances`, `ha`, `assets` (the Garage public bucket), `s3` (the Garage S3 API). They point at `netuno-host`, `terra-host` and `proxmox-host.<domain>`, AdGuard rewrites created by the `adguard` tag from `cluster_backend_hosts` (only adds: after an IP change, remove the old rewrite in the UI first). `Backend` needs `extensionApis.enableBackend` in `k8s/apps/envoy-gateway.yaml`. Going back to Caddy means `caddy_enabled: true`, `just deploy-stacks caddy` and pointing the rewrites at netuno (the `adguard` tag would move them back to the gateway, so do not run it). Test a route without DNS with `curl --resolve <name>.<domain>:443:<cluster_gateway_ip>`.

## Atuin (on the cluster)

Atuin is no longer a stack: it runs on Kubernetes (`k8s/atuin/`, `https://atuin.<domain>`) with its data in the `atuin` database of the `postgres` stack (connection sealed by `just k8s-atuin`). Registration is closed (`ATUIN_OPEN_REGISTRATION` in `atuin.yaml`; set it to `true` only to add an account, then back). Client: `sync_address = "https://atuin.<domain>"` (managed in the dotfiles repo), `atuin login -u <user> -k <key>`; user, password and encryption key are in 1Password ("Homelab | Local", item "Atuin sync server") — without the key the history cannot be decrypted. Backup: the daily PostgreSQL dump.

## Garage Console (on the cluster)

Web and terminal interfaces for the Garage, from the [garage-console](https://github.com/frankjuniorr/garage-console) repo. Helm chart in `k8s/garage-console/` (Argo CD app `k8s/apps/garage-console.yaml`), `https://garage.<domain>`; the `gcon` terminal client points at the same address. Stateless.

- One login (`garage_console_user` in `stacks.yml`, `vault_garage_console_password`); whoever signs in administers the whole Garage.
- Secrets: `just k8s-garage-console` writes `k8s/garage-console/secrets.sealed.yaml`; commit it. Run it again when the password, the admin token or netuno's IP change. Changing `vault_garage_console_session_secret` signs everyone out.
- To browse objects the console creates an access key `garage-console` in Garage and grants it read/write on each bucket opened.
- **Backup:** buckets created through the console are mirrored automatically (see the `garage` stack); a new one is picked up within the hour and copied at the next 02:30 run.
- Version: `image.tag` in `values.yaml`, bumped by the release workflow of the app repo.

## Apps from `apps.yaml`

`scripts/app.py` (`just app-new | app-disable | app-purge`) generates `k8s/<name>/` and `k8s/apps/<name>.yaml` from `apps.yaml`; do not edit those files by hand (only `image.tag` survives a new run).

- Credentials: 1Password, vault "Homelab | Kestra", item `app <name>`. Nothing goes to the Ansible vault.
- Database: role and database `<name>`, created over SQL as `provisioner` (no PostgreSQL restart). It exists only on the server: after a rebuild, run `just app-new <name>` again before restoring the dump.
- Bucket: bucket `<name>` with its own key; mirrored like every bucket.
- PostgreSQL and the Garage admin API accept only the cluster nodes, so the commands run through the Kestra pod.
- The card in the Homepage comes from the HTTPRoute annotations; the wildcard DNS already resolves the name.
- `app-purge` needs the app disabled and merged; it writes a final dump to `~/homelab-purged/` and keeps a copy in the private Garage bucket `purged-apps`, which Garage expires after 90 days (`ARCHIVE_DAYS`; the nightly mirror keeps expired dumps for `garage_backup_keep_days` more).

## Acervo jobs (on the cluster)

- Chart `k8s/acervo` (namespace `acervo`): one suspended CronJob per job, used only as the template of the Jobs created by the Kestra flow `homelab.acervo.acervo-job` (schedules live in the flow; one execution at a time). The image comes from the private `acervo` repo; bump `image.tag` by hand.
- Data in the Garage bucket `acervo` (key `app-acervo`), downloaded by each job and uploaded at the end; covered by the Garage mirror like every bucket.
- `just k8s-acervo` seals `vault_acervo_ticktick_api_key`, `vault_acervo_openrouter_api_key`, `vault_acervo_plane_*`, `vault_acervo_github_read_token`, `vault_garage_acervo_access_key`/`_secret_key` and the registry token (1Password "Homelab | Local", "GitHub - Token GHCR Acervo").
- Job `zine` (weekdays 07:00) is the only one that writes outside: it marks FreshRSS articles as read, so it must run in exactly one place. It alone gets the Secret `acervo-zine` (FreshRSS API and the mailbox it reads, `vault_acervo_freshrss_*`, `vault_acervo_user_email`, `vault_acervo_smtp_password`). Preview without publishing or marking: env `DIGEST_DRY_RUN=true` and `ZINE_HTML_DIR=/tmp/zine`.
- Web: `web` Deployment (nginx, same config as the VPS portal) at `https://acervo.<domain>`; a sidecar mirrors `portal-site` from the bucket every 5 min with a read-only key (Secret `acervo-web`, `vault_garage_acervo_web_*`).
- Kestra may create Jobs in that namespace (so it can reach its secrets) and nothing else there.

## Kestra (on the cluster)

Operations flows. Helm chart in `k8s/kestra/` (Argo CD app `k8s/apps/kestra.yaml`), `https://kestra.<domain>`, database `kestra` of the `postgres` stack, no volume (execution files are lost on restart).

- Image built from `k8s/kestra/image/` by `.github/workflows/kestra-image.yml`; bump the tag in `values.yaml` together with the Dockerfile.
- **No SSH and no vault password.** Flows use SQL (`provisioner` role), APIs and repo scripts; secrets come from 1Password through a service account limited to the vault "Homelab | Kestra" (`secret('OP_TOKEN')`).
- All flows run inside the pod (Process runner): its limits cover them. Flows live in `k8s/kestra/flows/` and are uploaded with `just kestra-flows`, never synced from `main`. `homelab.apps`: `create-app` (prepares an app from a template, no release), `release-app` (tag, image, publish; adds the app to the Startpage) and `remove-app` (removes it from the Startpage; disable or delete, undoing wiki pages, Plane project and, on delete, the FreshRSS release feed that `create-app` subscribes); each pauses before merging. `homelab.ops`: `collect-logs` (on demand) and `health-check` (every 30 min; fails on a deployment not ready, a certificate near expiry or an app not answering); `alert-failures` notifies the phone when any homelab flow fails. `homelab.ops.restore-test` (day 1, 10:00) restores part of the latest snapshot of each repository (PostgreSQL dumps, Home Assistant backup, Atuin and VPS SQLite databases; no key files), checks that it reads and that the snapshot is recent; it uses the same item, and reports the result to healthchecks.io (field `restore_test_url` of "Healthchecks API"). `homelab.ops.backup-prune` (Sundays 09:00; input `dry_run`) applies the retention to the `homelab`, `local` and `vps` restic repositories with the item "Restic prune" of "Homelab | Kestra" (`just restic-prune-item`, again after rotating a key or password). That gives Kestra, and whoever controls it, read and delete access to all three backups.
- Secrets: `just k8s-kestra` (needs `op` signed in); commit the result. Login in 1Password ("Homelab | Local", item "Kestra - admin").

## CALM (on the cluster)

Helm chart in `k8s/calm/` (Argo CD app `k8s/apps/calm.yaml`, namespace `calm`), `https://calm.<domain>` (rewritten in AdGuard to the cluster gateway). The data was migrated from the SQLite of the netuno stack with `calm-api copy-to-postgres` and `copy-to-s3`. Rolling back to netuno loses everything changed on the cluster since then (there is no PostgreSQL to SQLite copy).

- One `api` and one `web` pod; only `web` is behind the gateway. Version: `image.tag` in `values.yaml` (both images), independent of `calm_image_version`. The CALM repo's release workflow bumps it with a pull request it merges itself (major versions are left open); Renovate does not track it.
- Stateless: items, lists and the tokens typed in the UI in the `calm` database of the `postgres` stack; pictures in the `calm` bucket of the `garage` stack. `/data` and `/tmp` are `emptyDir`.
- Secrets (database URL, S3 endpoint and key, optional Discogs/Apify/Spotify values from the `vault_calm_*` keys): `just k8s-calm` writes `k8s/calm/secrets.sealed.yaml`; commit it. Run it again when any of those values or netuno's IP change.
- The upload limit (64 MB) is enforced by nginx in the web pod; the HTTPRoute raises the request timeout to 300 s.
- Backup: the daily PostgreSQL dump and Garage mirror. The dump of the `calm` database and the bucket are not a single snapshot.

### CALM restore

1. Keep the app from writing: stop using it and, for a full restore, scale the `calm-api` Deployment to 0. Argo CD undoes that, so first disable auto-sync on the `root` Application and then on `calm` (`root` would re-enable it); turn both back on afterwards.
2. Database: `pg_restore` the newest `postgres/backup/calm-<date>.dump` (command in the `postgres` row above).
3. Pictures: "Garage restore runbook" below.
4. Start the app and compare `/api/v1/<collection>/stats` and a few pictures.

**Restore test (2026-12-24):** a fresh dump of `calm` and the bucket mirror were restored into disposable, isolated PostgreSQL and Garage containers on netuno. Row counts and contents of every table matched, the pictures matched byte by byte, and a CALM API pointed at the copy served them. **Not tested:** restoring those two folders from Duplicati (Google Drive).

## Startpage (on the cluster)

Browser start page from the [startpage](https://github.com/frankjuniorr/startpage) repo. Helm chart in `k8s/startpage/` (Argo CD app `k8s/apps/startpage.yaml`, namespace `startpage`), `https://home.<domain>`.

- Links live in the `startpage` database of the `postgres` stack; live data is read from the Homepage's internal, undocumented API (`http://homepage.homepage.svc.cluster.local:3000` with the public host name). Check the page after updating Homepage.
- No authentication (LAN/VPN only): anyone who reaches it can edit the links.
- The Home Assistant dashboard (Startpage 0.2.0+) uses `STARTPAGE_HA_URL`, `STARTPAGE_HA_TOKEN` (`vault_homepage_ha_token`, shared with the Homepage; re-run `just k8s-startpage` after rotating it) and `STARTPAGE_HA_AGENT`, sealed in `startpage-env`.
- `just k8s-startpage` seals the database URL and the initial links (`stacks/templates/startpage-links.json.j2`, VPS links from `vault_homepage_vps_links`). The links only seed an empty database. Afterwards `release-app` adds each published app to the "Cluster" column (never changing an existing link) and `remove-app` removes it, through `startpage-api` inside the cluster; if the Startpage is down they only warn. Apps not published by the flow are added by hand on the page.

## Wiki.js (cluster)

Helm chart in `k8s/wikijs/` (Argo CD app `k8s/apps/wikijs.yaml`, namespace `wikijs`), `https://wiki.<domain>`. Wiki.js 3.x, one replica, no volume: pages, assets and settings live in the `wikijs` database of the `postgres` stack.

- `just k8s-wikijs` seals `DATABASE_URL`, `ADMIN_EMAIL` and `ADMIN_PASS` (`vault_postgres_wikijs_password`, `vault_wikijs_admin_*`). The admin variables are only read on the first start against an empty database.
- Theme, locale, menus and storage targets are configured in the app (kept in the database), not in the chart.
- Backup: the daily PostgreSQL dump.

## Vault keys (`stacks/group_vars/all/vault.yml`)

`vault_healthchecks_restic_netuno_url` / `vault_healthchecks_ha_backup_url` (ping addresses), `vault_adguard_admin_password` (reference copy), `vault_adguard_admin_password_hash` (bcrypt, used by AdGuard), `vault_tailscale_authkey`, `vault_duplicati_ui_password`, `vault_duplicati_settings_key`, `vault_homepage_vps_links` (list of `{name, href, icon}` shown in Homepage), optional `vault_calm_discogs_token` / `vault_calm_apify_token` / `vault_calm_spotify_client_id` / `vault_calm_spotify_client_secret` (CALM integrations; empty when absent), `vault_postgres_superuser_password` / `vault_postgres_atuin_password` / `vault_postgres_calm_password` / `vault_postgres_wikijs_password` / `vault_postgres_provisioner_password` / `vault_postgres_kestra_password` / `vault_kestra_admin_password`, `vault_garage_rpc_secret` (64 hex) / `vault_garage_admin_token` / `vault_garage_console_password` / `vault_garage_console_session_secret` (32+ chars) / `vault_garage_calm_access_key` (`GK` + 24 hex) / `vault_garage_calm_secret_key` (64 hex), `vault_garage_backup_access_key` / `vault_garage_backup_secret_key` (same formats). Edit with `just secrets-edit stacks`.

## Offsite backup (restic)

Role `restic-backup` (`just deploy-stacks backup`, flag `backup_enabled`): a systemd timer on netuno (04:45, `homelab-backup.service`) sends `/opt/stacks` to the `restic-homelab` bucket (`cloud/`). Database data dirs, the Garage data/meta, Duplicati and the AdGuard query log are excluded: the dumps and the bucket mirror are what gets copied. The run fails (and pings healthchecks.io `/fail`) when the upload fails or a dump or the mirror is older than 26 h; `restic check` runs on Sundays. The Home Assistant backup also has its own check (`vault_healthchecks_ha_backup_url`): success when a recent one was copied and uploaded, `/fail` otherwise.

Home Assistant (`backup_haos_enabled`): HA makes its own automatic backup (Settings → System → Backups: daily 02:30, 3 copies, not encrypted — restic encrypts off-site; set in the UI, not managed by Ansible). Before restic, the script mounts the Samba share `backup` of `terra` read-only and mirrors the `.tar` files into `/opt/stacks/homeassistant/backup`. A failed copy, or no `automatic_backup_*` in the last 26 h, fails the run.

- The key on netuno reads and creates, never deletes. Retention (7 daily, 4 weekly, 6 monthly) runs from the control machine: `just backup-prune` (prune key from 1Password; `--dry-run` to preview). It is manual for now.
- On netuno: `sudo restic-homelab snapshots`, `sudo systemctl start homelab-backup`, `journalctl -u homelab-backup`, `sudo homelab-backup --test-alert`.
- Restore: `sudo restic-homelab restore latest --target /var/tmp/restore --include /opt/stacks/<dir>`; databases then follow the PostgreSQL restore runbook.
- Without netuno: any machine with restic, the key `restic-homelab` and the repository password (both in 1Password), repository `gs:<bucket>:/`.

## Duplicati job runbook (manual, in the UI)

Backup window: PostgreSQL dumps and the Garage mirror **02:30** → Proxmox vzdump **03:00** (whole VMs, local storage, keeps 3 daily) → Duplicati **04:00** (stack data, off-site). The job lives in Duplicati's own config DB (`duplicati/data`), not in this repo.

1. Open `https://duplicati.<domain>` and log in with `vault_duplicati_ui_password` (`just secrets-view stacks`; also keep it in 1Password).
2. **Add backup → Configure a new backup.** Name: `netuno-stacks`. Encryption: **AES-256 (built-in)**; generate a long passphrase and **save it in 1Password first** ("Homelab | Local", e.g. item "Duplicati — netuno-stacks"). Without it the backup is unrecoverable. Also store the settings key (`vault_duplicati_settings_key`) there.
3. **Destination: Google Drive.** Storage type "Google Drive", folder e.g. `homelab/duplicati/netuno-stacks`; click **AuthID → "Use OAuth"**, sign in, paste the AuthID token back, then **Test connection**.
4. **Source data:** `/source/` (= `/opt/stacks`, read-only). Add these **exclude filters** ("Exclude files"/regex as needed):
   - `/source/duplicati/` — Duplicati's own config/local DB (meaningless to back up into itself).
   - `/source/postgres/data/` — live database files, not consistent when copied; `postgres/backup/` has the dumps.
   - `/source/garage/data/` and `/source/garage/meta/` — live object storage; `garage/backup/` has the mirror.
   - Optional: `/source/glances/` (nothing stateful).
   Keep `caddy/data/` (internal CA root key), `adguard/`, `tailscale/state/`, `postgres/backup/`, `garage/backup/` and **all of `calm/`**: `calm/backup/` (consistent dumps), `calm/data/media/` and the live `calm/data/calm.db` + `-wal` + `-shm` (fallback, see restore order below).
   **CALM restore order:** (1) the newest `calm/backup/calm-<date>.db` → copy it to `data/calm.db` (with the stack stopped and no `-wal`/`-shm` left behind); (2) only if no valid dump exists, restore `calm/data/calm.db` **together with** its `-wal`/`-shm` from the same version and run `PRAGMA integrity_check;` before using it.
5. **Schedule:** daily at **04:00** (after the 02:30 dump and the 03:00 vzdump).
6. **Options:** retention **"Smart backup retention"** (or custom `7D:1D,4W:1W,12M:1M`); remote volume size 50 MB (default is fine); advanced option `--backup-test-samples=3` (verifies samples after every run). Save.
7. **Run now** once and check the log (no warnings about locked/changing files under `calm/data`).
8. **Real restore test** (do not skip): Restore → pick the latest version → restore `calm/backup/calm-<date>.db` and one other folder (e.g. `caddy/data`) to `/backups/restore-test/` (container path; host `/opt/stacks/duplicati/backups/restore-test`) → on netuno run `sqlite3 <file> "PRAGMA integrity_check;"` (or `docker run --rm -v <dir>:/r keinos/sqlite3:<ver> sqlite3 /r/<file> "PRAGMA integrity_check;"`) and expect `ok`. Delete the restore-test folder afterwards. Restore-test findings (2026-12-09): tick **"Restore read/write permissions"** in the restore options, otherwise files come back as `root` with default modes (e.g. Caddy's `root.key`, 0600 originally, came back 0644) — after a real recovery also `chown` each stack's data to its `data_owner`; the stack role does this on the next deploy. Restoring `calm.db` **alone** loses everything still in the `-wal` (a restored copy showed the old items but none of the post-migration lists), so for CALM restore the dump or `calm.db` + `-wal` + `-shm` together.
9. Export the job config (**Export → To file**, with passwords encrypted) and keep it in 1Password next to the passphrase.

## Garage restore runbook

The steps restore `calm`; for any other bucket see the end of this section. Restores the mirror into an **empty** Garage (new server or lost `data/`/`meta/`). Run on netuno.

1. Deploy the stack with the same vault keys (`just deploy-stacks garage`): the access key and the empty bucket are recreated. Then stop the sidecar right away: `sudo docker stop garage-backup`. (On its own it refuses to mirror an empty bucket, but not once the app has uploaded something.) Keep the app stopped until the end.
2. If `/opt/stacks/garage/backup/` is gone, restore it from Duplicati (to `/backups/...`, since `/source` is read-only), move it back, then `sudo chown -R 10002:10002 /opt/stacks/garage/backup`.
3. Copy and verify (the sidecar's key is read-only: give it write first and take it back afterwards):
   ```bash
   cd /opt/stacks/garage
   KEY=$(sudo grep '^GARAGE_BACKUP_ACCESS_KEY=' .env | cut -d= -f2)
   sudo docker exec garage /garage bucket allow --write calm --key "$KEY"
   sudo docker compose run --rm --no-deps --entrypoint rclone backup copy /backup/calm garage:calm
   sudo docker compose run --rm --no-deps --entrypoint rclone backup check /backup/calm garage:calm
   sudo docker exec garage /garage bucket deny --write calm --key "$KEY"
   ```
4. `sudo docker start garage-backup`, then start the app.

Any other bucket (after `calm`, with the sidecar still stopped): recreate it (console or `garage bucket create <name>`) and recreate its keys and permissions, which are not in the mirror; then run `sudo /usr/local/sbin/garage-backup-grant`, let the sidecar's key write for the copy and take that back:
```bash
KEY=$(sudo grep '^GARAGE_BACKUP_ACCESS_KEY=' /opt/stacks/garage/.env | cut -d= -f2)
sudo docker exec garage /garage bucket allow --write <name> --key "$KEY"
sudo docker compose run --rm --no-deps --entrypoint rclone backup copy /backup/<name> garage:<name>
sudo docker exec garage /garage bucket deny --write <name> --key "$KEY"
```
A single deleted or overwritten object: same `copy`, with `/backup/deleted/<date>` as the source and `--include <key>`.
Metadata corruption with `data/` intact: stop the stack, copy the newest `meta/snapshots/<timestamp>/db.sqlite` over `meta/db.sqlite`, delete `meta/db.sqlite-wal` and `-shm`, start (objects written after the snapshot are missing: copy them back from the mirror).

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
