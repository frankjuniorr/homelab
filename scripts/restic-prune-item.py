#!/usr/bin/env python3
"""Creates or updates the 1Password item read by the Kestra flow `backup-prune`.

The item lives in the vault "Homelab | Kestra" and gives Kestra the key that deletes from the backup buckets and
the repository passwords (which also allow reading them). Values go from the Ansible vault and 1Password to
`op` through stdin and are never printed. Run again after rotating any of them.
"""

import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ANSIBLE_VAULT = ROOT / "stacks/group_vars/all/vault.yml"
VAULT_PASS = Path.home() / ".config/homelab-iac/.vault_pass"
ORIGINS = ["homelab", "local", "vps"]
ITEM = "Restic prune"
VAULT = "Homelab | Kestra"


def run(*cmd, stdin=None, check=True):
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=check)


def main():
    text = run("ansible-vault", "view", str(ANSIBLE_VAULT), "--vault-password-file", str(VAULT_PASS)).stdout
    values = dict(re.findall(r'(?m)^(vault_[a-z_]+): "(.*)"$', text))
    key = run("op", "document", "get", "GCP - Chave da service account restic-prune", "--vault", "Homelab | Local").stdout

    fields = [{"id": "key", "label": "key", "type": "CONCEALED", "value": key}]
    for origin in ORIGINS:
        fields.append({"id": f"bucket_{origin}", "label": f"bucket_{origin}", "type": "CONCEALED",
                       "value": values[f"vault_backup_bucket_{origin}"]})
        fields.append({"id": f"password_{origin}", "label": f"password_{origin}", "type": "CONCEALED",
                       "value": values[f"vault_restic_password_{origin}"]})

    current = run("op", "item", "get", ITEM, "--vault", VAULT, "--format", "json", check=False)
    if current.returncode == 0:
        item = json.loads(current.stdout)
        item["fields"] = fields
        run("op", "item", "edit", item["id"], "--vault", VAULT, stdin=json.dumps(item))
        print(f'"{ITEM}" updated in "{VAULT}"')
    else:
        item = {"title": ITEM, "category": "SECURE_NOTE", "fields": fields}
        run("op", "item", "create", "--vault", VAULT, "-", stdin=json.dumps(item))
        print(f'"{ITEM}" created in "{VAULT}"')


if __name__ == "__main__":
    main()
