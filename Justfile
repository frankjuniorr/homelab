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
    @cp -f scripts/pre-commit.sh .git/hooks/pre-commit
    @chmod +x .git/hooks/pre-commit
    @echo "Hook installed successfully."

# Configuração inicial do ambiente:
# 1. Instala o hook e verifica dependências do host
# 2. Instala coleções Ansible do Galaxy (infra + stacks)
# 3. Configura o SSH local (~/.ssh/config) e /etc/hosts a partir do inventário
init: install-hooks
    cd scripts && ./check_dependencies.sh
    ansible-galaxy install -r infra/requirements.yml
    ansible-galaxy collection install -r stacks/requirements.yml
    cd infra && {{ansible_cmd}} configure-ssh.yaml

############################################################################
# DEPLOY
############################################################################
# Deploy completo: infra (VMs no Proxmox) → stacks (docker-compose na netuno)
deploy: deploy-infra deploy-stacks

# Camada infra: imagem/template cloud-init, VMs (netuno, terra), job de vzdump e Docker na netuno
deploy-infra: secrets-encrypt init
    cd infra && {{ansible_cmd}} main.yaml --tags "proxmox-init,deploy-infra"
    cd infra && {{ansible_cmd}} main.yaml --tags "post-deploy"

# Apenas as VMs (netuno/Docker e terra/Home Assistant OS)
deploy-vms:
    cd infra && {{ansible_cmd}} main.yaml --tags "vms"

# Camada stacks: AdGuard → Tailscale → Duplicati na netuno
# Exemplos: just deploy-stacks | just deploy-stacks adguard | just deploy-stacks duplicati
deploy-stacks tag="docker-stacks":
    cd stacks && {{ansible_cmd}} main.yaml --tags "{{tag}}"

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

# TUI interativa para revisar/aprovar/mergear PRs (requer gum)
pr-review:
    @./scripts/pr-review.sh

# Lista PRs abertos de forma não interativa (para scripts / Claude)
pr-list:
    @./scripts/pr-review.sh --list
