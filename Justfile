set shell := ["bash", "-c"]

# Variáveis
export VAULT_PASS_FILE := home_dir() + "/.config/homelab-iac/.vault_pass"

hosts_file  := justfile_directory() + "/shared/hosts.yaml"
vault_file  := justfile_directory() + "/stacks/group_vars/all/vault.yml"

# Helper para rodar ansible com o inventário compartilhado (Ansible-Vault descriptografa em runtime)
ansible_cmd := "ansible-playbook -i " + quote(hosts_file) + " --vault-password-file " + VAULT_PASS_FILE

default:
    @just --list

############################################################################
# FIRST USE
############################################################################
# Copia o sample de hosts para shared/hosts.yaml (apenas se não existir)
init-hosts:
    @test ! -f shared/hosts.yaml && cp -v shared/hosts.sample.yaml shared/hosts.yaml || echo "shared/hosts.yaml already exists"

############################################################################
# INIT
############################################################################
# Instala o git pre-commit hook (garante que os arquivos de segredos estão criptografados)
install-hooks:
    @echo "Installing git pre-commit hook..."
    @cp -f scripts/pre-commit.sh "$(git rev-parse --git-path hooks)/pre-commit"
    @chmod +x "$(git rev-parse --git-path hooks)/pre-commit"
    @echo "Hook installed successfully."

# Configuração inicial do ambiente:
# 1. Instala o hook e verifica dependências do host
# 2. Instala coleções Ansible do Galaxy (infra + stacks)
# 3. Configura o SSH local (~/.ssh/config) e /etc/hosts a partir do inventário
# 4. Confia na CA raiz do Caddy nesta máquina (pula se o Caddy ainda não foi implantado)
init: install-hooks
    cd scripts && ./check_dependencies.sh
    ansible-galaxy install -r infra/requirements.yml
    ansible-galaxy collection install -r stacks/requirements.yml
    cd infra && {{ansible_cmd}} configure-ssh.yaml
    ./scripts/trust-caddy-ca.sh

# Instala a CA raiz do Caddy como confiável nesta máquina (sistema + browsers); roda também no `init`
trust-ca:
    ./scripts/trust-caddy-ca.sh

############################################################################
# DEPLOY
############################################################################
# Deploy completo: infra (VMs no Proxmox) → stacks (docker-compose na netuno)
deploy: deploy-infra deploy-stacks trust-ca

# Camada infra: imagem/template cloud-init, VMs (netuno, terra), apps do HA, job de vzdump e Docker na netuno
deploy-infra: secrets-encrypt init
    cd infra && {{ansible_cmd}} main.yaml --tags "proxmox-init,deploy-infra"
    cd infra && {{ansible_cmd}} main.yaml --tags "post-deploy"

# Instala/atualiza o K3s nos nós do cluster (também roda no deploy-infra; não precisa de sudo local)
deploy-k8s: secrets-encrypt
    cd infra && {{ansible_cmd}} main.yaml --tags "k3s"

# Bootstrap do Argo CD e do app raiz (só na primeira vez; depois o Argo se atualiza sozinho pelo Git).
# Para testar um branch: just deploy-argocd <branch>
deploy-argocd revision="main":
    KUBECONFIG="$HOME/.kube/homelab.yaml" kubectl apply --server-side --force-conflicts -k k8s/argocd
    KUBECONFIG="$HOME/.kube/homelab.yaml" kubectl wait --for=condition=Established crd/applications.argoproj.io --timeout=120s
    KUBECONFIG="$HOME/.kube/homelab.yaml" kubectl -n argocd rollout status deployment/argocd-server --timeout=600s
    sed 's|targetRevision: main|targetRevision: {{revision}}|' k8s/bootstrap/root.yaml | KUBECONFIG="$HOME/.kube/homelab.yaml" kubectl apply -f -

# Cria/renova a CA intermediária do cluster (assinada pela CA do Caddy na netuno) como SealedSecret
k8s-ca:
    ./scripts/k8s-intermediate-ca.py

# Atualiza o campo Notes das VMs no Proxmox (não precisa de sudo local)
deploy-notes: secrets-encrypt
    cd infra && {{ansible_cmd}} main.yaml --tags "notes"

# Empurra só o configuration.yaml gerenciado para o Home Assistant (valida; reverte se falhar; reinicia o core)
deploy-ha-config:
    cd infra && {{ansible_cmd}} main.yaml --tags "haos-config"

# Aplica só o IP fixo e o DNS do Home Assistant (só o AdGuard, sem fallback público)
deploy-ha-dns:
    cd infra && {{ansible_cmd}} main.yaml --tags "haos-dns"

# Faz as VMs Ubuntu manterem as chaves SSH quando o cloud-init roda de novo (também no deploy-infra)
deploy-ssh-hostkeys:
    cd infra && {{ansible_cmd}} main.yaml --tags "ssh-hostkeys"

# Gera e sela os segredos do Homepage do cluster (services.yaml + tokens) em k8s/homepage/secrets.sealed.yaml
k8s-homepage: secrets-encrypt
    cd stacks && {{ansible_cmd}} k8s-homepage.yaml

# Gera e sela a conexão do Atuin com o Postgres em k8s/atuin/secrets.sealed.yaml
k8s-atuin: secrets-encrypt
    cd stacks && {{ansible_cmd}} k8s-atuin.yaml

# Gera e sela as conexões do CALM do cluster (Postgres, Garage e integrações) em k8s/calm/secrets.sealed.yaml
k8s-calm: secrets-encrypt
    cd stacks && {{ansible_cmd}} k8s-calm.yaml

# Gera e sela o login e as conexões do Garage Console em k8s/garage-console/secrets.sealed.yaml
k8s-garage-console: secrets-encrypt
    cd stacks && {{ansible_cmd}} k8s-garage-console.yaml

# Gera e sela a conexão do Postgres, o acesso ao Home Assistant e os links iniciais da Startpage em k8s/startpage/secrets.sealed.yaml
k8s-startpage: secrets-encrypt
    cd stacks && {{ansible_cmd}} k8s-startpage.yaml

# Gera e sela o ambiente do Wiki.js (Postgres e conta admin inicial) em k8s/wikijs/secrets.sealed.yaml
k8s-wikijs: secrets-encrypt
    cd stacks && {{ansible_cmd}} k8s-wikijs.yaml

# Gera e sela a configuração do Kestra (Postgres, login e token do 1Password) em k8s/kestra/secrets.sealed.yaml
k8s-kestra: secrets-encrypt
    cd stacks && {{ansible_cmd}} k8s-kestra.yaml

# Sela os segredos dos jobs do Acervo (precisa do `op` logado); commitar o resultado
k8s-acervo: secrets-encrypt
    cd stacks && {{ansible_cmd}} k8s-acervo.yaml

# Cria (ou reaplica) um app do apps.yaml: chart, banco, bucket e segredos. Ex.: just app-new demo --database --bucket (--private: imagem privada)
app-new +args:
    python3 scripts/app.py new {{args}}

# Tira o app do ar mantendo os dados (vale após o merge)
app-disable name:
    python3 scripts/app.py disable {{name}}

# Apaga os dados de um app já desativado (dump final e confirmação digitando o nome)
app-purge +args:
    python3 scripts/app.py purge {{args}}

# Envia os flows de k8s/kestra/flows para o Kestra (cria ou atualiza)
kestra-flows: secrets-encrypt
    python3 scripts/kestra-flows.py

# Instala/configura/inicia os apps do Home Assistant declarados em haos_addons (File editor, Samba, Terminal & SSH)
deploy-ha-addons:
    cd infra && {{ansible_cmd}} main.yaml --tags "haos-addons"

# Monta o compartilhamento Samba do Home Assistant em ~/mnt/haos (CIFS + fstab/automount); pede a senha do sudo
mount-ha:
    cd infra && {{ansible_cmd}} mount-ha.yaml --ask-become-pass

# Apenas as VMs (netuno/Docker e terra/Home Assistant OS)
deploy-vms:
    cd infra && {{ansible_cmd}} main.yaml --tags "vms"

# Camada stacks: AdGuard → Tailscale → Duplicati → Glances → PostgreSQL → Garage → CALM → Caddy na netuno
# Exemplos: just deploy-stacks | just deploy-stacks adguard | just deploy-stacks calm | just deploy-stacks postgres | just deploy-stacks garage
deploy-stacks tag="docker-stacks":
    cd stacks && {{ansible_cmd}} main.yaml --tags "{{tag}}"

# Envia (ou substitui) um arquivo no bucket público do Garage: https://assets.<domain>/<nome>
# Exemplo: just upload-asset ~/Downloads/homelab-logo.png homelab-branding/homelab-logo.png
#          just upload-asset ~/Pictures/wallpapers homelab-branding/wallpapers
upload-asset file name="":
    ./scripts/upload-asset.sh "{{file}}" "{{name}}"

############################################################################
# DESTROY
############################################################################
# Destruição total: remove as VMs e o template do Proxmox e limpa SSH/known_hosts locais
destroy:
    cd infra && {{ansible_cmd}} destroy.yaml --tags "destroy-all"

# Remove apenas as VMs do Proxmox, mantendo arquivos locais
destroy-infra:
    cd infra && {{ansible_cmd}} destroy.yaml --tags "destroy-infra"

############################################################################
# MAINTENANCE & UPDATES
############################################################################
# Atualiza todos os SOs (Proxmox host + VMs)
update:
    cd infra && {{ansible_cmd}} update-os.yaml --tags "update-all"

# Atualiza apenas os sistemas operacionais convidados (Ubuntu; o HAOS se atualiza sozinho)
update-guests:
    cd infra && {{ansible_cmd}} update-os.yaml --tags "update-guests"

# Atualiza apenas o host Proxmox (Debian)
update-proxmox:
    cd infra && {{ansible_cmd}} update-os.yaml --tags "update-proxmox"

############################################################################
# POWER MANAGEMENT
############################################################################
# Liga todas as VMs no Proxmox
start:
    cd infra && {{ansible_cmd}} power-management.yaml --tags "start"

# Desliga todas as VMs no Proxmox
stop:
    cd infra && {{ansible_cmd}} power-management.yaml --tags "stop"

############################################################################
# SECRETS (Ansible-Vault)
# hosts  = shared/hosts.yaml (inventário + segredos de infra)
# stacks = stacks/group_vars/all/vault.yml (segredos dos stacks)
############################################################################
# Cria o arquivo de senha do vault se não existir em ~/.config/homelab-iac/.vault_pass
secrets-keygen:
    @test ! -d ~/.config/homelab-iac && mkdir -p ~/.config/homelab-iac
    @test ! -f {{VAULT_PASS_FILE}} && openssl rand -base64 32 > {{VAULT_PASS_FILE}} && chmod 600 {{VAULT_PASS_FILE}} || echo "Vault password file already exists"

# Criptografa os arquivos de segredos que ainda estiverem em texto claro
secrets-encrypt:
    @for f in {{hosts_file}} {{vault_file}}; do \
        if [ -f "$f" ] && ! grep -q "\$ANSIBLE_VAULT" "$f"; then \
            ansible-vault encrypt "$f" --vault-password-file {{VAULT_PASS_FILE}} && echo "$f encrypted"; \
        fi; \
    done

# Edita um arquivo criptografado no editor padrão: just secrets-edit [hosts|stacks]
secrets-edit target="hosts":
    @ansible-vault edit {{ if target == "stacks" { vault_file } else { hosts_file } }} --vault-password-file {{VAULT_PASS_FILE}}

# Visualiza um arquivo descriptografado no terminal: just secrets-view [hosts|stacks]
secrets-view target="hosts":
    @ansible-vault view {{ if target == "stacks" { vault_file } else { hosts_file } }} --vault-password-file {{VAULT_PASS_FILE}}

# Descriptografa permanentemente (use com cautela; rode secrets-encrypt antes de commitar)
secrets-decrypt target="hosts":
    @ansible-vault decrypt {{ if target == "stacks" { vault_file } else { hosts_file } }} --vault-password-file {{VAULT_PASS_FILE}}

############################################################################
# UTILS
############################################################################
# Liga/Desliga o plugin de saída estética (beautiful_output); use `off` para debugar
plugin state:
    @if [ "{{state}}" == "on" ]; then \
        sed -i '/^# *stdout_callback = beautiful_output/s/^# *//' infra/ansible.cfg stacks/ansible.cfg; \
        echo "Plugin 'beautiful_output' ATIVADO."; \
    elif [ "{{state}}" == "off" ]; then \
        sed -i '/^stdout_callback = beautiful_output/s/^/# /' infra/ansible.cfg stacks/ansible.cfg; \
        echo "Plugin 'beautiful_output' DESATIVADO."; \
    else \
        echo "Use: just plugin on ou just plugin off"; \
    fi

# Diagnóstico completo da infraestrutura (requer `gum`)
doctor:
    ./scripts/doctor.sh

# Imprime as URLs (via gateway do cluster/TLS) dos serviços habilitados (feature flags em stacks/group_vars/all/stacks.yml)
urls:
    #!/usr/bin/env bash
    set -euo pipefail
    flags=stacks/group_vars/all/stacks.yml
    domain=$(awk -F': *' '$1=="homelab_domain" {print $2}' stacks/group_vars/all/vars.yml)
    enabled() { awk -F': *' -v k="$1_enabled" '$1==k {print $2}' "$flags" | grep -q '^true'; }
    printf "%-16s %s\n" "Proxmox"        "https://proxmox.$domain"
    enabled adguard   && printf "%-16s %s\n" "AdGuard Home"   "https://adguard.$domain"
    enabled duplicati && printf "%-16s %s\n" "Duplicati"      "https://duplicati.$domain"
    enabled glances   && printf "%-16s %s\n" "Glances"        "https://glances.$domain"
    printf "%-16s %s\n" "Homepage"       "https://homepage.$domain"
    printf "%-16s %s\n" "Atuin (sync)"   "https://atuin.$domain"
    printf "%-16s %s\n" "Argo CD"        "https://argocd.$domain"
    printf "%-16s %s\n" "CALM"           "https://calm.$domain"
    printf "%-16s %s\n" "Garage Console" "https://garage.$domain"
    printf "%-16s %s\n" "Kestra"         "https://kestra.$domain"
    printf "%-16s %s\n" "Startpage" "https://home.$domain"
    printf "%-16s %s\n" "Home Assistant" "https://ha.$domain"

# TUI interativa para revisar/aprovar/mergear PRs (requer gum)
pr-review:
    @./scripts/pr-review.sh

# Lista PRs abertos de forma não interativa (para scripts / Claude)
pr-list:
    @./scripts/pr-review.sh --list

############################################################################
# RELEASE
############################################################################
# Update CHANGELOG.md, commit, tag vX.Y.Z and push. Usage: just release 1.2.3
release VERSION:
    #!/usr/bin/env bash
    set -euo pipefail
    v="{{VERSION}}"; tag="v${v#v}"
    [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]] \
      || { echo "error: '{{VERSION}}' is not SemVer (X.Y.Z or X.Y.Z-rc.N)"; exit 1; }
    [[ -z "$(git status --porcelain)" ]] || { echo "error: working tree is not clean"; exit 1; }

    branch="$(gh repo view --json defaultBranchRef -q .defaultBranchRef.name)"
    git checkout "$branch"
    git pull --ff-only origin "$branch"
    git fetch --quiet --force --tags origin
    ! git rev-parse -q --verify "refs/tags/$tag" >/dev/null || { echo "error: $tag already exists"; exit 1; }

    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    if [[ -f cliff.toml ]]; then
      cp cliff.toml "$tmp/cliff.toml"
    else
      curl -fsSL -o "$tmp/cliff.toml" \
        https://raw.githubusercontent.com/frankjuniorr/github-pipelines/v1/actions/release-notes/cliff.toml
    fi
    docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/app" -v "$tmp/cliff.toml:/cliff.toml:ro" \
      orhunp/git-cliff:2.14.2@sha256:1e696a381a1b0366bb6ccbb6bd4e50e73473fda88eab3a757b95e0d0d66c9531 \
      --config /cliff.toml --tag "$tag" --output /app/CHANGELOG.md

    git add CHANGELOG.md
    git commit -m "🔖 chore(release): $tag"
    git tag -a "$tag" -m "$tag"
    git push --atomic origin "$branch" "$tag"
    echo "==> pushed $tag, the release workflow takes it from here: gh run list --branch $tag"

############################################################################
# CLOUD (GCP, Terraform in cloud/)
############################################################################
# Autentica no GCP (credencial de aplicação usada pelo Terraform)
cloud-login:
    gcloud auth application-default login

# Inicializa o Terraform com o bucket de state (cloud/backend.hcl)
cloud-init:
    terraform -chdir=cloud init -backend-config=backend.hcl

# Mostra o que mudaria na GCP e salva o plano
cloud-plan:
    terraform -chdir=cloud plan -out=tfplan

# Aplica o plano salvo pelo cloud-plan
cloud-apply:
    terraform -chdir=cloud apply tfplan

# Formata os arquivos .tf (o CI reprova se estiverem fora do padrão)
cloud-fmt:
    terraform fmt -recursive cloud

# Cria as chaves das service accounts e as senhas do restic (1Password e Ansible Vault); não entram no state
cloud-keys:
    ./scripts/cloud-backup-keys.py

# Copia a chave da Places API (saída do Terraform) para o 1Password, de onde o app-new do zen-api a lê
cloud-places-key:
    ./scripts/cloud-places-key.py

############################################################################
# BACKUP
############################################################################
# Copia do 1Password/Ansible Vault para o cofre do Kestra o que o flow backup-prune precisa
restic-prune-item: secrets-encrypt
    python3 scripts/restic-prune-item.py

# Aplica a retenção no bucket (7 diários, 4 semanais, 6 mensais) com a chave de prune do 1Password
backup-prune origin="homelab" *args:
    ./scripts/backup-prune.py {{origin}} {{args}}
