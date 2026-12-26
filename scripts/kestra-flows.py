#!/usr/bin/env python3
"""Uploads the flows of k8s/kestra/flows to Kestra, creating or updating them."""
import base64, os, pathlib, subprocess, sys, urllib.error, urllib.request
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOMAIN = os.environ.get("HOMELAB_DOMAIN", "frank.lab.io")
vault = yaml.safe_load(subprocess.run(
    ["ansible-vault", "view", str(ROOT / "stacks/group_vars/all/vault.yml"), "--vault-password-file",
     os.path.expanduser("~/.config/homelab-iac/.vault_pass")], capture_output=True, text=True, check=True).stdout)
AUTH = "Basic " + base64.b64encode(f"admin@{DOMAIN}:{vault['vault_kestra_admin_password']}".encode()).decode()


def send(method, path, body):
    req = urllib.request.Request(f"https://kestra.{DOMAIN}/api/v1/main{path}", data=body, method=method,
                                 headers={"Authorization": AUTH, "Content-Type": "application/x-yaml"})
    urllib.request.urlopen(req, timeout=60)


for file in sorted((ROOT / "k8s/kestra/flows").glob("*.yaml")):
    body = file.read_bytes()
    flow = yaml.safe_load(body)
    try:
        try:
            send("PUT", f"/flows/{flow['namespace']}/{flow['id']}", body)
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            send("POST", "/flows", body)
    except urllib.error.HTTPError as error:
        sys.exit(f"{file.name}: HTTP {error.code} {error.read().decode()[:300]}")
    print(f"{flow['namespace']}/{flow['id']}: uploaded")
