#!/usr/bin/env python3
"""Apply the retention policy to a restic repository, with the prune key.

The machines being backed up cannot delete anything, so this runs from the control machine:
the key comes from 1Password into tmpfs and is gone when the command ends.
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VAULT = ROOT / "stacks/group_vars/all/vault.yml"
VAULT_PASS = Path.home() / ".config/homelab-iac/.vault_pass"
KEEP = ["--keep-daily", "7", "--keep-weekly", "4", "--keep-monthly", "6"]


def capture(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


def main():
    origin = sys.argv[1] if len(sys.argv) > 1 else "homelab"
    vault = capture("ansible-vault", "view", str(VAULT), "--vault-password-file", str(VAULT_PASS))
    values = dict(re.findall(r'(?m)^(vault_[a-z_]+): "(.*)"$', vault))
    key = capture("op", "document", "get", "GCP - Chave da service account restic-prune", "--vault", "Homelab | Local")

    with tempfile.TemporaryDirectory(dir=os.environ.get("XDG_RUNTIME_DIR")) as tmp:
        path = Path(tmp) / "key.json"
        path.write_text(key)
        env = {
            **os.environ,
            "GOOGLE_APPLICATION_CREDENTIALS": str(path),
            "RESTIC_REPOSITORY": f"gs:{values[f'vault_backup_bucket_{origin}']}:/",
            "RESTIC_PASSWORD": values[f"vault_restic_password_{origin}"],
        }
        sys.exit(subprocess.run(["restic", "forget", "--retry-lock", "10m", "--prune", *KEEP, *sys.argv[2:]], env=env).returncode)


if __name__ == "__main__":
    main()
