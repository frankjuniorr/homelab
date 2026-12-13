#!/usr/bin/env bash

# Função: check_encrypted_file
# Objetivo: Verificar se um arquivo contém os metadados do Ansible-Vault antes de permitir o commit.
#           Se não estiver criptografado, criptografa automaticamente e re-adiciona ao stage.
check_encrypted_file() {
  local file="$1"

  if [ -f "$file" ]; then
    # IMPORTANTE: Usamos 'git show :path' para olhar o conteúdo que está no STAGE
    if git show :"$file" | grep -q "\$ANSIBLE_VAULT"; then
      return 0
    else
      echo "⚠️  $file is not encrypted. Running 'just secrets-encrypt'..."
      just secrets-encrypt
      git add "$file"
      echo "✅ $file encrypted and re-staged."
    fi
  fi
}

# Função: run_secrets_check
# Objetivo: Bloqueia o commit se houver segredos/dados pessoais no que está no STAGE (repo PÚBLICO).
#           Regras em scripts/check-secrets.py; termos pessoais em ~/.config/homelab-iac/secrets-blocklist.
run_secrets_check() {
  if [ -x scripts/check-secrets.py ]; then
    scripts/check-secrets.py || exit 1
  else
    echo "⚠️  scripts/check-secrets.py not found or not executable — secrets check SKIPPED."
  fi
}

# Função: ensure_plugin_on
# Objetivo: Garante que o plugin estético do Ansible esteja ativado ao commitar (infra e stacks).
ensure_plugin_on() {
  if command -v just >/dev/null 2>&1; then
    just plugin on
  else
    sed -i '/^# *stdout_callback = beautiful_output/s/^# *//' infra/ansible.cfg stacks/ansible.cfg
    echo "Plugin 'beautiful_output' ATIVADO via fallback (sed)."
  fi
}

# Função: add_git_files
# Objetivo: Garante que os arquivos modificados e adicionados ao stage sejam processados corretamente.
add_git_files() {
  FILES=$(git diff --cached --name-only --diff-filter=ACMR)
  if [ -n "$FILES" ]; then
    git add $FILES
  fi
}

# Função: ensure_scripts_executable
# Objetivo: Garante que todos os scripts na pasta scripts/ tenham permissão de execução.
ensure_scripts_executable() {
  chmod +x scripts/*.sh
  chmod +x "$(git rev-parse --git-path hooks)/pre-commit"
}

ensure_scripts_executable
check_encrypted_file "shared/hosts.yaml"
check_encrypted_file "stacks/group_vars/all/vault.yml"
run_secrets_check
ensure_plugin_on
add_git_files

exit 0
