#!/usr/bin/env python3
"""Create the backup credentials that must not live in the Terraform state.

For each service account in `terraform output`: a JSON key, stored in 1Password; for the
writers, also the key and a new restic repository password in the Ansible Vault. The prune
key goes to 1Password only. Safe to run again: what already exists is left alone.

The organization policy forbids new keys: lift it for this project first and restore it
right after (cloud/CLAUDE.md).
"""

import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VAULT = ROOT / "stacks/group_vars/all/vault.yml"
VAULT_PASS = Path.home() / ".config/homelab-iac/.vault_pass"
OP_VAULT = "Homelab | Local"


def run(*cmd, stdin=None, env=None):
    result = subprocess.run(cmd, input=stdin, capture_output=True, text=True, env=env)
    if result.returncode:
        sys.exit(f"{cmd[0]} {cmd[1]} failed: {result.stderr.strip()}")
    return result.stdout


def op_titles():
    items = json.loads(run("op", "item", "list", "--vault", OP_VAULT, "--format", "json"))
    return {item["title"] for item in items}


def create_key(email):
    token = run("gcloud", "auth", "application-default", "print-access-token").strip()
    env = {**os.environ, "CLOUDSDK_AUTH_ACCESS_TOKEN": token}
    # tmpfs, only readable by this user
    with tempfile.TemporaryDirectory(dir=os.environ.get("XDG_RUNTIME_DIR")) as tmp:
        path = Path(tmp) / "key.json"
        cmd = ["gcloud", "iam", "service-accounts", "keys", "create", str(path), f"--iam-account={email}"]
        # A policy change takes a few minutes to reach IAM
        for _ in range(30):
            result = subprocess.run(cmd, capture_output=True, text=True, env=env)
            if not result.returncode:
                return path.read_text()
            if "disableServiceAccountKeyCreation" not in result.stderr:
                break
            time.sleep(20)
        sys.exit(f"gcloud failed: {result.stderr.strip()}")


def main():
    accounts = json.loads(run("terraform", f"-chdir={ROOT / 'cloud'}", "output", "-json", "service_accounts"))
    vault = run("ansible-vault", "view", str(VAULT), "--vault-password-file", str(VAULT_PASS))
    titles = op_titles()

    for name, email in sorted(accounts.items()):
        origin = name.removeprefix("restic-")
        title = f"GCP - Chave da service account restic-{origin}"
        is_writer = name != "prune"
        in_vault = f"vault_gcs_key_{origin}:" in vault

        if title in titles:
            if not is_writer or in_vault:
                print(f"{origin}: already done")
                continue
            key = run("op", "document", "get", title, "--vault", OP_VAULT)
        else:
            key = create_key(email)
            # Stored before anything else: it cannot be downloaded again
            run("op", "document", "create", "-", "--vault", OP_VAULT, "--title", title,
                "--file-name", f"restic-{origin}.json", stdin=key)

        if is_writer:
            password = secrets.token_urlsafe(32)  # secrets-ok: generated at run time
            item = {"title": f"Restic - Senha do repositório {origin}", "category": "PASSWORD",
                    "fields": [{"id": "password", "type": "CONCEALED", "purpose": "PASSWORD", "value": password}]}
            run("op", "item", "create", "--vault", OP_VAULT, "-", stdin=json.dumps(item))
            # Written after each account, so a later failure loses nothing
            block = "\n".join("  " + line for line in key.strip().splitlines())
            vault = vault.rstrip("\n") + (
                f'\nvault_gcs_key_{origin}: |\n{block}'
                f'\nvault_restic_password_{origin}: "{password}"\n')
            run("ansible-vault", "encrypt", "--vault-password-file", str(VAULT_PASS),
                "--output", str(VAULT), "-", stdin=vault)

        print(f"{origin}: ready")


if __name__ == "__main__":
    main()
