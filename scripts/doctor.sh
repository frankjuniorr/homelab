#!/bin/bash
# doctor.sh - Homelab Healthcheck Diagnostic Tool (Enhanced with gum)
# Managed by "homelab"

# --- Colors (Terminal Theme) ---
COLOR_HEADER="5"    # Magenta (Standard)
COLOR_SUBHEADER="6" # Cyan (Standard)
COLOR_SUCCESS="2"   # Green (Standard)
COLOR_ERROR="1"     # Red (Standard)
COLOR_INFO="0"      # White/Light Grey (Standard)

# Check if gum is installed
if ! command -v gum &>/dev/null; then
  echo "Error: 'gum' is not installed. Please install it to run this script."
  echo "Visit: https://github.com/charmbracelet/gum"
  exit 1
fi

# --- Helper Functions ---

function header() {
  gum style \
    --foreground="$COLOR_HEADER" --border-foreground="$COLOR_HEADER" --border double \
    --align center --width=70 --margin "1 2" --padding "0 2" --bold \
    "$1"
}

function subheader() {
  echo
  gum style --foreground="$COLOR_SUBHEADER" --bold "=== $1 ==="
}

function check_ssh() {
  local host=$1
  if ssh -q -o BatchMode=yes -o ConnectTimeout=3 "$host" exit; then
    return 0
  else
    return 1
  fi
}

# Standard table style for the script
TABLE_STYLE=" --border.foreground=$COLOR_SUBHEADER"

# --- 1. Proxmox Checks ---
header "🖥️ PROXMOX DIAGNOSTIC"
if check_ssh "root@proxmox"; then
  subheader "📂 QCOW2 Images Size (/var/lib/vz/images)"
  ssh root@proxmox "ls -lh /var/lib/vz/images/*.qcow2 2>/dev/null" | awk '{print $5 "," $9}' | gum table $TABLE_STYLE --print --columns "Size,Path"

  subheader "🖥️ Running Status (VMs)"
  ssh root@proxmox "qm list" | tail -n +2 | awk '{print $1 "," $2 "," $3 "," $4 "," $5}' | gum table $TABLE_STYLE --print --columns "VMID,Name,Status,Memory(MB),Disk(GB)"

else
  gum style --foreground "$COLOR_ERROR" --bold "❌ SSH to Proxmox failed."
fi

# --- 2. Guest Services & Reachability ---
header "🌐 GLOBAL SERVICES STATUS"
ALL_HOSTS=("root@proxmox" "netuno" "indra" "ganesha" "lakshmi")
service_data=""
for host in "${ALL_HOSTS[@]}"; do
  display_name=$(echo "$host" | sed 's/root@//')
  status="🔴 OFFLINE"
  ssh_ok="❌ NO"
  cockpit_ok="❌ NO"

  if check_ssh "$host"; then
    ssh_ok="✅ YES"
    # Check for both cockpit.socket (common in Ubuntu) and cockpit.service
    # Added 2>/dev/null to avoid "Transport endpoint is not connected" noise during transients
    if ssh -q "$host" "systemctl is-active --quiet cockpit.socket 2>/dev/null || systemctl is-active --quiet cockpit 2>/dev/null"; then
      cockpit_ok="✅ YES"
    fi
    status="🟢 ONLINE"
  fi
  service_data+="$display_name,$status,$ssh_ok,$cockpit_ok\n"
done
echo -e "$service_data" | sed '/^$/d' | gum table $TABLE_STYLE --print --columns "Host,Status,SSH,Cockpit"

# --- 3. Network Ports ---
header "🔌 LISTENING PORTS"
for host in "${ALL_HOSTS[@]}"; do
  display_name=$(echo "$host" | sed 's/root@//')
  subheader "Host: $display_name"
  if check_ssh "$host"; then
    # Conditionally use sudo: only if not connecting as root
    cmd_prefix=""
    [[ "$host" != root@* ]] && cmd_prefix="sudo "

    ssh -q "$host" "${cmd_prefix}lsof -iTCP -sTCP:LISTEN -P -n 2>/dev/null | tail -n +2 | awk '{print \$9 \",\" \$1}' | sed 's/.*://' | sort -nu" | gum table $TABLE_STYLE --print --columns "Port,Process"
  else
    gum style --foreground "$COLOR_ERROR" "🔴 Host $display_name is OFFLINE"
  fi
done

# --- 4. Service Checks ---
header "📦 SERVICES DEEP DIVE"

# Feature flags (<name>_enabled) live in stacks/group_vars/all/stacks.yml — single source of truth.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FLAGS_FILE="$REPO_ROOT/stacks/group_vars/all/stacks.yml"

function flag_enabled() {
  awk -F': *' -v k="${1}_enabled" '$1==k {print $2}' "$FLAGS_FILE" | grep -q '^true'
}

# HTTP status of a URL (000 when unreachable). -k: Proxmox/Caddy use self-signed/internal certs.
function http_code() {
  curl -ks -o /dev/null -m 4 -w "%{http_code}" "$1" 2>/dev/null || echo "000"
}

DOCKER_OK=false
check_ssh "netuno" && DOCKER_OK=true
DOCKER_PS=""
$DOCKER_OK && DOCKER_PS=$(ssh -q netuno "docker ps -a --format '{{.Names}}|{{.Status}}'" 2>/dev/null)

# Docker services: "flag-name|container|description"
DOCKER_SERVICES=(
  "adguard|adguardhome|DNS + ad-blocking"
  "tailscale|tailscale|Subnet router (remote access)"
  "duplicati|duplicati|Encrypted off-site backup"
  "glances|glances|Host & container monitor"
  "postgres|postgres|Central PostgreSQL (cluster apps)"
  "postgres|postgres-maint|PostgreSQL provisioning + daily dump"
  "garage|garage|S3 object storage (cluster apps)"
  "garage|garage-backup|Garage daily bucket mirror"
  "calm|calm-web|CALM collections catalog (web)"
  "calm|calm-api|CALM collections catalog (api)"
  "calm|calm-dump|CALM daily SQLite dump"
  "caddy|caddy|TLS reverse proxy"
)

subheader "🐳 Docker services (VM netuno)"
rows=""
for entry in "${DOCKER_SERVICES[@]}"; do
  IFS='|' read -r name container desc <<<"$entry"
  if flag_enabled "$name"; then flag="✅ enabled"; else flag="⏸️  disabled"; fi
  state=$(grep -E "^${container}\|" <<<"$DOCKER_PS" | cut -d'|' -f2)
  if ! $DOCKER_OK; then
    result="❓ netuno unreachable"
  elif flag_enabled "$name"; then
    if [[ "$state" == Up* ]]; then result="🟢 running ($state)"; else result="🔴 expected up, got: ${state:-no container}"; fi
  else
    if [[ -z "$state" || "$state" != Up* ]]; then result="⚪ stopped (as intended)"; else result="🟠 running but disabled!"; fi
  fi
  rows+="$name,$desc,$flag,${result//,/;}\n"
done
echo -e "$rows" | sed '/^$/d' | gum table $TABLE_STYLE --print --columns "Service,Role,Flag,Status"

# Kubernetes: asks the control plane, so it works without a local kubeconfig
subheader "☸️  Kubernetes nodes (K3s)"
k8s_rows=$(ssh -q indra "sudo -n k3s kubectl get nodes --no-headers 2>/dev/null" | awk '{print $1 "," $2 "," $3 "," $5}')
if [ -n "$k8s_rows" ]; then
  echo "$k8s_rows" | gum table $TABLE_STYLE --print --columns "Node,Status,Roles,Version"
else
  gum style --foreground "$COLOR_ERROR" "🔴 Cluster unreachable (is indra up and K3s installed?)"
fi

subheader "🐙 Argo CD applications"
argo_rows=$(ssh -q indra "sudo -n k3s kubectl -n argocd get applications --no-headers 2>/dev/null" | awk '{print $1 "," $2 "," $3}')
if [ -n "$argo_rows" ]; then
  echo "$argo_rows" | gum table $TABLE_STYLE --print --columns "Application,Sync,Health"
else
  gum style --foreground "$COLOR_ERROR" "🔴 No Argo CD applications found"
fi

# Backup freshness: Duplicati only copies what the dump sidecars write, so a silently failing dump
# would leave the off-site backup without a fresh database. Alert when the newest dump is too old.
DUMP_MAX_AGE_HOURS=26   # daily dump at 02:30 + slack
subheader "💾 Database dumps (VM netuno)"
dump_rows=""
if flag_enabled calm; then
  if $DOCKER_OK; then
    # "<epoch> <file>" of the newest dump; sudo because /opt/stacks/calm/backup belongs to uid 10001
    newest=$(ssh -q netuno "sudo -n find /opt/stacks/calm/backup -maxdepth 1 -name 'calm-*.db' -printf '%T@ %f\n' 2>/dev/null | sort -n | tail -1")
    if [[ -z "$newest" ]]; then
      dump_state="🔴 no dump found (check: docker logs calm-dump)"
    else
      age_h=$(( ($(date +%s) - ${newest%%.*}) / 3600 ))
      file=${newest#* }
      if (( age_h <= DUMP_MAX_AGE_HOURS )); then
        dump_state="🟢 $file (${age_h}h ago)"
      else
        dump_state="🔴 stale: $file (${age_h}h ago > ${DUMP_MAX_AGE_HOURS}h) — check: docker logs calm-dump"
      fi
    fi
  else
    dump_state="❓ netuno unreachable"
  fi
  dump_rows+="calm,/opt/stacks/calm/backup,${dump_state//,/;}\n"
else
  dump_rows+="calm,/opt/stacks/calm/backup,⚪ disabled\n"
fi
if flag_enabled postgres; then
  if $DOCKER_OK; then
    # every database (listed, or created on the server by `provisioner`) plus the roles file needs a recent dump
    listed=$(awk -F'[][]' '/^postgres_app_databases:/ {gsub(/,/," ",$2); print $2}' "$FLAGS_FILE")
    live=$(ssh -q netuno "sudo -n docker exec postgres psql -U postgres -Atc \"SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres'\"" 2>/dev/null)
    for item in $(printf '%s\n' $listed $live | sort -u) globals; do
      newest=$(ssh -q netuno "sudo -n find /opt/stacks/postgres/backup -maxdepth 1 -name '${item}-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].*' ! -name '*.tmp' -printf '%T@ %f\n' 2>/dev/null | sort -n | tail -1")
      if [[ -z "$newest" ]]; then
        dump_state="🔴 no dump found (check: docker logs postgres-maint)"
      else
        age_h=$(( ($(date +%s) - ${newest%%.*}) / 3600 ))
        if (( age_h <= DUMP_MAX_AGE_HOURS )); then
          dump_state="🟢 ${newest#* } (${age_h}h ago)"
        else
          dump_state="🔴 stale: ${newest#* } (${age_h}h ago > ${DUMP_MAX_AGE_HOURS}h) — check: docker logs postgres-maint"
        fi
      fi
      dump_rows+="postgres (${item}),/opt/stacks/postgres/backup,${dump_state//,/;}\n"
    done
  else
    dump_rows+="postgres,/opt/stacks/postgres/backup,❓ netuno unreachable\n"
  fi
else
  dump_rows+="postgres,/opt/stacks/postgres/backup,⚪ disabled\n"
fi
if flag_enabled garage; then
  if $DOCKER_OK; then
    # the sidecar touches last-success after each complete mirror (the mirrored files themselves rarely change)
    newest=$(ssh -q netuno "sudo -n find /opt/stacks/garage/backup -maxdepth 1 -name 'last-success' -printf '%T@' 2>/dev/null")
    if [[ -z "$newest" ]]; then
      dump_state="🔴 never mirrored (check: docker logs garage-backup)"
    else
      age_h=$(( ($(date +%s) - ${newest%%.*}) / 3600 ))
      if (( age_h <= DUMP_MAX_AGE_HOURS )); then
        dump_state="🟢 mirrored ${age_h}h ago"
      else
        dump_state="🔴 stale: mirrored ${age_h}h ago > ${DUMP_MAX_AGE_HOURS}h — check: docker logs garage-backup"
      fi
    fi
  else
    dump_state="❓ netuno unreachable"
  fi
  dump_rows+="garage,/opt/stacks/garage/backup,${dump_state//,/;}\n"
else
  dump_rows+="garage,/opt/stacks/garage/backup,⚪ disabled\n"
fi
if flag_enabled backup; then
  # written by homelab-backup only when the upload and every freshness check succeeded
  newest=$(ssh -q netuno "sudo -n find /var/lib/homelab-backup -maxdepth 1 -name 'last-success' -printf '%T@' 2>/dev/null")
  if [[ -z "$newest" ]]; then
    dump_state="🔴 never succeeded (check: journalctl -u homelab-backup)"
  else
    age_h=$(( ($(date +%s) - ${newest%%.*}) / 3600 ))
    if (( age_h <= DUMP_MAX_AGE_HOURS )); then
      dump_state="🟢 uploaded ${age_h}h ago"
    else
      dump_state="🔴 stale: uploaded ${age_h}h ago > ${DUMP_MAX_AGE_HOURS}h — check: journalctl -u homelab-backup"
    fi
  fi
  dump_rows+="offsite (restic),gs bucket,${dump_state//,/;}\n"
  if flag_enabled backup_haos; then
    newest=$(ssh -q netuno "sudo -n find /opt/stacks/homeassistant/backup -maxdepth 1 -name 'automatic_backup_*.tar' -printf '%T@\n' 2>/dev/null | sort -n | tail -1")
    if [[ -z "$newest" ]]; then
      dump_state="🔴 no automatic backup copied (check: journalctl -u homelab-backup)"
    else
      age_h=$(( ($(date +%s) - ${newest%%.*}) / 3600 ))
      # copied once a day, so a healthy copy can be almost two schedules old
      if (( age_h <= DUMP_MAX_AGE_HOURS + 3 )); then
        dump_state="🟢 ${age_h}h ago"
      else
        dump_state="🔴 stale: ${age_h}h ago — check the automatic backup in Home Assistant"
      fi
    fi
    dump_rows+="home assistant,/opt/stacks/homeassistant/backup,${dump_state//,/;}\n"
  fi
else
  dump_rows+="offsite (restic),gs bucket,⚪ disabled\n"
fi
echo -e "$dump_rows" | sed '/^$/d' | gum table $TABLE_STYLE --print --columns "Stack,Dump dir,Newest dump"

# The S3 port is restricted by host rules (unit garage-port-firewall); without them it is open to the LAN
if flag_enabled garage && $DOCKER_OK; then
  if ssh -q netuno "sudo -n iptables -t raw -S PREROUTING 2>/dev/null | grep -q GARAGE-PORT"; then
    gum style --foreground "$COLOR_SUCCESS" "🟢 Garage S3 port restricted to the cluster nodes"
  else
    gum style --foreground "$COLOR_ERROR" "🔴 Garage S3 port NOT restricted (check: systemctl status garage-port-firewall)"
  fi
fi

# Same for the UIs that the cluster gateway reaches on netuno (no flag: the rules are harmless when disabled)
for stack in glances duplicati; do
  flag_enabled "$stack" && $DOCKER_OK || continue
  if ssh -q netuno "sudo -n iptables -t raw -S PREROUTING 2>/dev/null | grep -q ${stack^^}-PORT"; then
    gum style --foreground "$COLOR_SUCCESS" "🟢 ${stack} port restricted to the cluster nodes"
  else
    gum style --foreground "$COLOR_ERROR" "🔴 ${stack} port NOT restricted (check: systemctl status ${stack}-port-firewall)"
  fi
done

# Services living in their own VM / on the hypervisor (not docker, no feature flag)
subheader "🖥️ VM & host services"
ha_code=$(http_code "http://terra")
pve_code=$(http_code "https://proxmox:8006")
vm_rows=""
[[ "$pve_code" =~ ^(200|301|302|401)$ ]] && pve="🟢 UI responding ($pve_code)" || pve="🔴 UI not responding ($pve_code)"
[[ "$ha_code" =~ ^(200|301|302|307)$ ]] && ha="🟢 UI responding ($ha_code)" || ha="🔴 UI not responding ($ha_code)"
vm_rows+="Proxmox VE,hypervisor (bare metal),$pve\n"
vm_rows+="Home Assistant,VM terra (HAOS),$ha\n"
echo -e "$vm_rows" | sed '/^$/d' | gum table $TABLE_STYLE --print --columns "Service,Where,Status"

# HTTPS exposure through the cluster gateway
if $DOCKER_OK; then
  subheader "🔐 URLs"
  just --justfile "$REPO_ROOT/Justfile" --working-directory "$REPO_ROOT" urls 2>/dev/null | gum style --foreground "$COLOR_INFO"
fi

# --- 6. Local Configuration ---
header "⚙️ LOCAL CONFIGURATION"
subheader "📝 /etc/hosts (Nodes)"
grep -E "proxmox|netuno|terra|indra|ganesha|lakshmi" /etc/hosts | awk '{print $1 "," $2}' | gum table $TABLE_STYLE --print --columns "IP,Hostname"

subheader "🔒 Local SSH Configuration (~/.ssh/config)"
if [ -f ~/.ssh/config ]; then
  gum style --foreground "$COLOR_INFO" "$(cat ~/.ssh/config)"
else
  gum style --foreground "$COLOR_ERROR" --bold "❌ ~/.ssh/config NOT found."
fi

subheader "📂 Local SSH Config (~/.ssh/servers/homelab.conf)"
if [ -f ~/.ssh/servers/homelab.conf ]; then
  gum style --foreground "$COLOR_INFO" "$(cat ~/.ssh/servers/homelab.conf)"
else
  gum style --foreground "$COLOR_ERROR" --bold "❌ ~/.ssh/servers/homelab.conf NOT found."
fi


echo ""
gum style --foreground "$COLOR_SUCCESS" --bold "🎉 Diagnostic Complete!"
