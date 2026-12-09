# infra/ — Proxmox layer

Ansible that turns an empty Proxmox into the Phase 1 guests. Read the root `CLAUDE.md` first (commands, conventions, secrets). Run everything from the repo root with `just`.

```
just/ansible → infra/*.yaml → Proxmox (SSH + qm/pvesh) and guests (SSH)
```

## Layout

- `main.yaml` — deploy playbook (tags: `proxmox-init`, `deploy-infra`, `vms`, `vzdump`, `haos-addons`, `proxmox-api-token`, `docker`, `post-deploy`)
- `mount-ha.yaml` — runs on localhost (role `haos-samba-mount`, tag `haos-mount`, `just mount-ha`)
- `destroy.yaml`, `update-os.yaml`, `power-management.yaml`, `configure-ssh.yaml` — destroy / OS updates / start-stop / local SSH + `/etc/hosts`
- `roles/` — one role per concern; `library/ssh_copy_key.py` — custom module that installs the SSH key using the password
- `group_vars/all.yml` — network gateway, timezone, external DNS
- Inventory: `../shared/hosts.yaml` (see root `CLAUDE.md`)

## What it builds

- **VM `netuno`** (key `docker`, `192.168.1.51`, id 200): Ubuntu 24.04 cloud-init clone (`create-proxmox-vms`), then role `docker-host`: Docker Engine + Compose, systemd-resolved stub listener disabled (port 53 for AdGuard), IP forwarding (Tailscale subnet router), `/opt/stacks`. The `.51` address is deliberately the LAN's DNS address.
- **VM `terra`** (key `haos`, `192.168.1.54`, id 201): Home Assistant OS from the official qcow2 (OVMF + q35), `create-proxmox-vms/tasks/4-provision-haos.yml`. No cloud-init: it boots on DHCP and `4b-haos-static-ip.yml` then sets the fixed address from the inventory (`haos.ansible_host`) through the QEMU guest agent (`ha network update`: static IP, gateway, DNS = netuno + external), waiting for the Supervisor first (a few minutes on the first boot). Idempotent: it only changes the IP when it differs. `4c-haos-config.yml` then pushes the managed `configuration.yaml` (template `templates/haos/configuration.yaml.j2`: the default HA config) through the guest agent into `/mnt/data/supervisor/homeassistant/`: only when the sha256 differs, backup to `.bak`, `ha core check`, rollback on failure, then `ha core restart`. Tag `haos-config` / `just deploy-ha-config`. Edits made inside HA to that file are overwritten — change the template instead. **HA ≥ 2026.11 migrates the `http:` YAML block to `/config/.storage/http` once and ignores YAML afterwards**, so `4d-haos-http-store.yml` sets `use_x_forwarded_for` + `trusted_proxies` (= netuno, needed behind Caddy) directly in that store with the core stopped (stop → patch with a throwaway container of the HA image → start); idempotent. Do not put `http:` back in `configuration.yaml` (it raises a repair issue). Pinned in `roles/create-proxmox-vms/defaults/main.yml` (`haos_version`; check that the `haos_ova-<ver>.qcow2.xz` asset exists before bumping — 18.5 had none).
- **HA apps (add-ons)**: `4e-haos-addons.yml` (+ `4e-haos-addon-item.yml`) reconciles the declarative list `haos_addons` in `roles/create-proxmox-vms/defaults/main.yml` (slug, `options`, `network`, `boot`, `start`): install when missing (`ha apps install`), write options/boot/network only when they differ, start when stopped (restart when options changed). Runs in `just deploy-infra` (after 4c/4d) and alone with tag `haos-addons` / `just deploy-ha-addons`. Facts verified on the VM: the CLI is `ha apps` (`ha addons` is an alias) and has NO `options`/`boot` subcommand (it silently prints the app list), so those go through the Supervisor REST API from inside the `hassio_cli` container (`$SUPERVISOR_TOKEN`) via `docker exec`. An installed app has no `installed` key in `ha apps info` (use `version`). Slugs: `core_configurator` (File editor), `core_samba` (Samba share), `core_ssh` (Terminal & SSH, port 22 is disabled by default, so `network: 22/tcp: 22`; key-only auth with the public key of `ssh_public_key_file`, empty password). The Samba login (same as Home Assistant) is `vault_haos_samba_username`/`vault_haos_samba_password` on the `haos` host in the encrypted inventory (empty in `shared/hosts.sample.yaml`); tasks that carry it use `no_log`.
- **Local mount of HA** (`haos-samba-mount`, `mount-ha.yaml`, `just mount-ha`): on this machine only. Installs `cifs-utils` (pacman), writes `~/.config/homelab-iac/haos-samba.cred` (0600, outside the repo), creates `~/mnt/haos` and adds a CIFS fstab entry for `//<haos ip>/config` with `nofail,_netdev,x-systemd.automount,x-systemd.idle-timeout=60,x-systemd.mount-timeout=10` (boot never waits for terra; mounts on first access). Needs sudo (package, fstab, mount). Not part of `init`/`deploy` because of that. Change `haos_samba_share` / `haos_mount_point` in the role defaults to expose another share/path.
- **Weekly vzdump** (`proxmox-backup-jobs`): job `homelab-weekly`, Sundays 03:00, `snapshot` + `zstd`, keeps 3, storage `local` (same Proxmox host — add an external destination later if you need host-loss protection).
- **Homepage API token** (`proxmox-api-token`, runs in `deploy-infra`): idempotently creates the read-only user `homepage@pve` (role `PVEAuditor` on `/`) and the token `homepage` (`--privsep 0`). Proxmox shows a token secret only once, so at creation it is written to `~/.config/homelab-iac/homepage_proxmox_token` (0600, outside the repo, never printed); the stacks layer reads it from there and falls back to `vault_homepage_proxmox_token_secret`. If the token exists but the file does not, delete the token on Proxmox (`pveum user token remove homepage@pve homepage`) and re-run `just deploy-infra` to regenerate it. Names must match `homepage_proxmox_token_id` in `stacks/group_vars/all/stacks.yml`. Also kept in 1Password (vault "Homelab | Local", item "Proxmox - Homepage API token").
- Guests: `ubuntu_vms` get `configure-guest-os` (user, sudo, SSH key, base packages, cockpit) and `dns-client` (resolv.conf pointing to `netuno`). `haos_hosts` are excluded from guest-OS plays.
- Local files updated by `configure-local-ssh`: `~/.ssh/config`, `~/.ssh/servers/homelab.conf`, `/etc/hosts`.

## Rules for this layer

- New role → add it to the right play in `main.yaml` with tags and host group, and update `shared/hosts.sample.yaml` if new host vars appear.
- `just destroy` removes VMs 200/201 and template 900 only; other VMs on the Proxmox host are never touched (IDs come from the inventory).
- The cloud-init template (ID 900) is deleted at the end of `just deploy-infra`.
- VM provisioning uses `qm` through shell scripts on purpose (the Proxmox modules failed to apply static cloud-init IPs).
- `configure-remote-ssh` runs `ssh-keygen -R` with `throttle: 1` — parallel hosts race on `~/.ssh/known_hosts` otherwise.
