#!/usr/bin/env python3
"""Copy the Places API key from `terraform output` to 1Password, where `just app-new zen-api` reads it.

The key goes through stdin, never through the command line. Safe to run again: it is updated.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ITEM = "Zen API - Google Places"
VAULT = "Homelab | Kestra"


def run(*cmd, stdin=None, check=True):
    result = subprocess.run(cmd, input=stdin, capture_output=True, text=True)
    if check and result.returncode:
        sys.exit(f"{cmd[0]} {cmd[1]} failed: {result.stderr.strip()}")
    return result


def main():
    key = run("terraform", f"-chdir={ROOT / 'cloud'}", "output", "-raw", "places_api_key").stdout.strip()
    found = run("op", "item", "get", ITEM, "--vault", VAULT, "--format", "json", "--reveal", check=False)
    if found.returncode:
        item = {"title": ITEM, "category": "API_CREDENTIAL",
                "fields": [{"id": "credential", "label": "credential", "type": "CONCEALED", "value": key}]}
        run("op", "item", "create", "--vault", VAULT, "-", stdin=json.dumps(item))
        print(f"{ITEM}: created")
        return
    item = json.loads(found.stdout)
    for field in item["fields"]:
        if field["id"] == "credential":
            field["value"] = key
    run("op", "item", "edit", item["id"], "--vault", VAULT, stdin=json.dumps(item))
    print(f"{ITEM}: updated")


if __name__ == "__main__":
    main()
