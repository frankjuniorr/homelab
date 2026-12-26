#!/usr/bin/env python3
"""Pre-commit guard for a PUBLIC repository: blocks commits that would leak secrets or personal data.

Runs from scripts/pre-commit.sh (installed by `just install-hooks`). Scans only what is STAGED:

  1. Vault files (shared/hosts.yaml, stacks/group_vars/all/vault.yml) must be Ansible-Vault encrypted.
  2. Forbidden files (.env, keys, vault password, local scratch/ignored dirs).
  3. Known secret formats in added lines (JWT, private keys, cloud/GitHub/Tailscale/OpenRouter tokens, bcrypt hashes).
  4. Literal credentials: `password|token|secret|api_key|authkey: <literal>` (Jinja/${}/vault_ references are fine).
  5. The REAL values stored in the encrypted vault/inventory (decrypted in memory with the vault password):
     if any appears in the staged diff, the commit is blocked. Needs ~/.config/homelab-iac/.vault_pass.
  2b. Plain `kind: Secret` manifests under k8s/ (SealedSecret is fine).
  6. A personal blocklist of regexes (hostnames, e-mail, ...) read from ~/.config/homelab-iac/secrets-blocklist
     (one regex per line, `#` comments). It lives OUTSIDE the repo on purpose: the terms are the sensitive part.

Matches are masked in the output. A false positive can be silenced per line with the marker `secrets-ok`
in the same line, or bypassed once with `git commit --no-verify` (think twice: the repo is public).
"""
import os
import re
import subprocess
import sys

HOME = os.path.expanduser("~")
VAULT_PASS = os.path.join(HOME, ".config/homelab-iac/.vault_pass")
BLOCKLIST = os.path.join(HOME, ".config/homelab-iac/secrets-blocklist")
VAULT_FILES = ["shared/hosts.yaml", "stacks/group_vars/all/vault.yml"]
SELF = "scripts/check-secrets.py"
ALLOW_MARKER = "secrets-ok"

FORBIDDEN_FILES = [
    (r"(^|/)\.env($|\.)", "environment file"),
    (r"\.(pem|key|p12|pfx|jks|kdbx)$", "key/certificate store"),
    (r"(^|/)id_(rsa|ed25519|ecdsa|dsa)(\.pub)?$", "SSH key"),
    (r"(^|/)\.vault_pass", "vault password file"),
    (r"(^|/)homepage_proxmox_token$", "generated API token file"),
    (r"(^|/)TODO\.md$", "personal scratch file"),
    (r"^(backup-no-git|homelab-local-no-git)/", "local-only directory"),
    (r"(^|/)secrets-blocklist$", "personal secrets blocklist"),
]

# (regex, label) — matched against each ADDED line
SECRET_PATTERNS = [
    (r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}", "JWT / long-lived token"),
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "private key"),
    (r"tskey-[A-Za-z0-9-]{10,}", "Tailscale key"),
    (r"\bgh[pousr]_[A-Za-z0-9]{30,}", "GitHub token"),
    (r"github_pat_[A-Za-z0-9_]{30,}", "GitHub token"),
    (r"\bAKIA[0-9A-Z]{16}\b", "AWS access key"),
    (r"\bsk-or-v1-[A-Za-z0-9]{20,}", "OpenRouter key"),
    (r"\bsk-ant-[A-Za-z0-9_-]{20,}", "Anthropic key"),
    (r"\bxox[abprs]-[A-Za-z0-9-]{10,}", "Slack token"),
    (r"\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{40,}", "bcrypt hash"),
    (r"https?://[^/\s:@]+:[^/\s@]+@", "credentials inside a URL"),
]

LITERAL_CREDENTIAL = re.compile(
    r"""(?ix)
    \b(pass(word|wd|phrase)?|secret|token|api[_-]?key|auth[_-]?key|credential)s?\b
    ["']?\s*[:=]\s*["']?
    (?P<value>[A-Za-z0-9/+_.=@!#%^&*~-]{12,})
    """
)
SAFE_VALUE_HINTS = ("{{", "}}", "${", "vault_", "lookup(", "{% raw", "changeme", "example", "<", "your-", "xxxx", "lookup")


def run(*args, check=False, input_=None):
    return subprocess.run(args, capture_output=True, text=True, check=check, input=input_)


def mask(text, keep=4):
    text = text.strip()
    return text[:keep] + "…" + f"({len(text)} chars)" if len(text) > keep else "***"


def staged_files():
    out = run("git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").stdout
    return [f for f in out.split("\0") if f]


def added_lines():
    """Yield (path, line_no, text) for every added line in the staged diff."""
    # Fixed prefixes + no external helpers: the user's git config (diff.mnemonicPrefix, noprefix, ...) must not change the format.
    diff = run(
        "git", "-c", "diff.mnemonicPrefix=false", "-c", "diff.noprefix=false", "diff", "--cached", "-U0",
        "--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", "--diff-filter=ACMR",
    ).stdout
    path, line_no = None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else None
        elif raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            line_no = int(m.group(1)) if m else 0
        elif raw.startswith("+") and not raw.startswith("+++"):
            if path:
                yield path, line_no, raw[1:]
            line_no += 1


def vault_values():
    """String values stored in the encrypted files (decrypted in memory only)."""
    if not os.path.isfile(VAULT_PASS):
        print("⚠️  secrets check: vault password not found — skipping the 'real vault values' check.")
        return set()
    try:
        import yaml  # PyYAML ships with Ansible
    except ImportError:
        print("⚠️  secrets check: PyYAML missing — skipping the 'real vault values' check.")
        return set()
    values = set()

    def walk(node):
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str):
            v = node.strip()
            if len(v) >= 12 and " " not in v and "{{" not in v:
                values.add(v)

    for f in VAULT_FILES:
        if not os.path.isfile(f):
            continue
        res = run("ansible-vault", "view", f, "--vault-password-file", VAULT_PASS)
        if res.returncode != 0:
            continue
        try:
            walk(yaml.safe_load(res.stdout))
        except Exception:
            pass
    return values


def load_blocklist():
    if not os.path.isfile(BLOCKLIST):
        return []
    rules = []
    for ln in open(BLOCKLIST, encoding="utf-8"):
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            try:
                rules.append(re.compile(ln, re.I))
            except re.error:
                print(f"⚠️  secrets check: invalid regex in {BLOCKLIST}: {ln}")
    return rules


def main():
    files = staged_files()
    if not files:
        return 0
    problems = []

    # 1. encrypted files really encrypted (in the staged blob)
    for f in VAULT_FILES:
        if f in files:
            blob = run("git", "show", f":{f}").stdout
            if not blob.startswith("$ANSIBLE_VAULT"):
                problems.append((f, 0, "vault file is NOT encrypted in the commit", ""))

    # 2. forbidden files
    for f in files:
        for rx, label in FORBIDDEN_FILES:
            if re.search(rx, f):
                problems.append((f, 0, f"forbidden file ({label})", ""))

    # 2b. Kubernetes manifests: a plain Secret is only base64, never commit one (use a SealedSecret)
    for f in files:
        if f.startswith("k8s/") and f.endswith((".yaml", ".yml", ".json")):
            blob = run("git", "show", f":{f}").stdout
            if re.search(r"""(?m)^\s*(- )?["']?kind["']?\s*:\s*["']?Secret["']?\s*,?\s*$""", blob):
                problems.append((f, 0, "plain Kubernetes Secret (seal it with kubeseal)", ""))

    # CHECK_SECRETS_NO_VAULT: inside Kestra there is no vault password; the pattern checks still run
    secrets = [] if os.environ.get("CHECK_SECRETS_NO_VAULT") else vault_values()
    blocklist = load_blocklist()

    for path, no, text in added_lines():
        if path in VAULT_FILES or path == SELF or ALLOW_MARKER in text:
            continue
        # 3. known formats
        for rx, label in SECRET_PATTERNS:
            m = re.search(rx, text)
            if m:
                problems.append((path, no, label, mask(m.group(0))))
        # 4. literal credential assignments
        m = LITERAL_CREDENTIAL.search(text)
        # SealedSecret ciphertext is safe to publish: long base64 starting with "Ag"
        sealed = m and path.startswith("k8s/") and re.match(r"Ag[A-Za-z0-9+/=]{100,}$", m.group("value"))
        if m and not sealed and not any(h in text for h in SAFE_VALUE_HINTS):
            problems.append((path, no, "literal credential assignment", mask(m.group("value"))))
        # 5. real values from the encrypted vault
        for s in secrets:
            if s in text:
                problems.append((path, no, "value that lives in the encrypted vault/inventory", mask(s)))
        # 6. personal blocklist
        for rx in blocklist:
            m = rx.search(text)
            if m:
                problems.append((path, no, "personal blocklist term", mask(m.group(0), keep=2)))

    if not problems:
        return 0

    print("\n🛑 Commit blocked: possible secret / personal data in the staged changes (public repo!)\n")
    seen = set()
    for path, no, label, sample in problems:
        key = (path, no, label)
        if key in seen:
            continue
        seen.add(key)
        where = f"{path}:{no}" if no else path
        print(f"  • {where}  —  {label}" + (f"  [{sample}]" if sample else ""))
    print(
        "\nFix it (move the value to the encrypted vault / reference it as a variable), or, if it is a false"
        f"\npositive, add `{ALLOW_MARKER}` to that line. Bypass once with `git commit --no-verify` only if you are sure.\n"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
