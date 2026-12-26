#!/usr/bin/env python3
"""Phases of the "remove app" Kestra flow (k8s/kestra/flows/remove-app.yaml).

check -> disable_pr -> [approval in Kestra] -> disable -> purge -> repository
`disable` takes the app off the cluster and keeps its data; `delete` mode also destroys database, bucket, key and
1Password item. Only apps listed in apps.yaml can be removed. Inputs come from REMOVE_* variables.
"""
import os, pathlib, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import newapp
from newapp import BOT, CODE, OWNER, REPO, api, clone, fail, github, out, run, secret

NAME = os.environ.get("REMOVE_NAME", "")
MODE = os.environ.get("REMOVE_MODE", "disable")
CONFIRM = os.environ.get("REMOVE_CONFIRM", "")
DELETE_REPOSITORY = os.environ.get("REMOVE_REPOSITORY") == "true"
newapp.NAME = NAME


def entry(work):
    """The app's lines in apps.yaml, or None."""
    import yaml
    return (yaml.safe_load((work / "apps.yaml").read_text()) or {}).get("apps", {}).get(NAME)


def engine_env(work, **extra):
    return dict(os.environ, APP_ROOT=str(work), APP_IN_CLUSTER="1", HOMELAB_DOMAIN=newapp.DOMAIN, **extra)


def branch_with(env, tmp, branch, argv, title, body, extra=None):
    """Runs an engine command on a branch of the homelab and opens (or reuses) its pull request; "" if no change."""
    work = clone(env, REPO, pathlib.Path(tmp) / "homelab")
    if run(["git", "ls-remote", "--exit-code", "origin", branch], cwd=work, env=env, check=False).returncode == 0:
        run(["git", "checkout", "-q", branch], cwd=work)
    else:
        run(["git", "checkout", "-q", "-b", branch], cwd=work)
    run([sys.executable, str(CODE / "scripts/app.py"), *argv], env=engine_env(work, **(extra or {})), show=True)
    run(["git", "add", "-A"], cwd=work)
    if run(["git", "status", "--porcelain"], cwd=work).stdout.strip():
        run([sys.executable, str(CODE / "scripts/check-secrets.py")], cwd=work,
            env=dict(os.environ, CHECK_SECRETS_NO_VAULT="1"), show=True)
        run(["git", *BOT, "commit", "-q", "-m", title], cwd=work)
        run(["git", "push", "-q", "origin", branch], cwd=work, env=env)
    if run(["git", "rev-list", "--count", f"origin/main..{branch}"], cwd=work).stdout.strip() == "0":
        return ""
    url = run(["gh", "pr", "list", "--repo", REPO, "--head", branch, "--json", "url", "-q", ".[0].url"], env=env).stdout.strip()
    return url or run(["gh", "pr", "create", "--repo", REPO, "--base", "main", "--head", branch, "--title", title,
                       "--body", body], env=env).stdout.strip()


def merge(env, url):
    if url and run(["gh", "pr", "view", url, "--json", "state", "-q", ".state"], env=env).stdout.strip() == "OPEN":
        run(["gh", "pr", "merge", url, "--squash", "--delete-branch"], env=env)
        print(f"merged {url}")


def check():
    if MODE not in ("disable", "delete"):
        fail("mode: disable or delete")
    env = github()
    with tempfile.TemporaryDirectory() as tmp:
        app = entry(clone(env, REPO, pathlib.Path(tmp) / "homelab"))
    if app is None:
        fail(f"{NAME} is not in apps.yaml: only apps created from it can be removed")
    if MODE == "delete":
        if CONFIRM != NAME:
            fail("to delete, type the app name in the confirmation field")
        data = [x for x, on in (("database", app.get("database")), ("bucket", app.get("bucket"))) if on]
        print(f"DELETE will destroy: {', '.join(data) or 'no data'}; repository: {'yes' if DELETE_REPOSITORY else 'kept'}")
    else:
        print("DISABLE takes the app off the cluster and keeps its data")


def disable_pr():
    env = github()
    with tempfile.TemporaryDirectory() as tmp:
        url = branch_with(env, tmp, f"app/{NAME}-disable", ["disable", NAME], f"🔧 chore: disable the {NAME} app",
                          f"Takes {NAME} off the cluster; its data is kept. Opened by the Kestra flow remove-app.")
    print(f"pull request: {url}" if url else "already disabled on main")
    out(pull_request=url)


def disable():
    env = github()
    merge(env, os.environ.get("REMOVE_PR", ""))
    for _ in range(60):   # Argo CD polls main every 3 minutes
        r = run(["kubectl", "get", "deployment", "-n", NAME, "-o", "name"], check=False)
        if r.returncode == 0 and not r.stdout.strip():
            print(f"{NAME} is off the cluster")
            return
        time.sleep(15)
    fail(f"{NAME} is still running after 15 minutes; check the root app in Argo CD")


def purge():
    if MODE != "delete":
        print("mode disable: data kept")
        return out(pull_request="")
    env = github()
    final = pathlib.Path.cwd() / "purged"   # kept as an output file of the execution
    with tempfile.TemporaryDirectory() as tmp:
        url = branch_with(env, tmp, f"app/{NAME}-purge", ["purge", NAME, "--confirm", CONFIRM],
                          f"🔥 chore: purge the {NAME} app",
                          f"Data of {NAME} destroyed by the Kestra flow remove-app; this removes its files.",
                          {"GARAGE_ADMIN_TOKEN": secret("Garage admin token"), "APP_PURGE_DIR": str(final)})
    merge(env, url)
    out(pull_request=url)


def repository():
    if MODE != "delete" or not DELETE_REPOSITORY:
        print("repository kept")
        return
    env = github()
    full = f"{OWNER}/{NAME}"
    repo = api(env, f"repos/{full}", missing_ok=True)
    if repo is None:
        print(f"{full} does not exist")
        return
    # only a repository that was generated from a template, never a template itself
    if repo.get("is_template") or not repo.get("template_repository"):
        fail(f"{full} was not generated from a template: delete it by hand if that is really wanted")
    api(env, f"repos/{full}", "DELETE")
    print(f"repository {full} deleted (its image in ghcr.io stays: delete the package by hand)")
    print("Also by hand: the wiki pages and the Plane project of the app.")


if __name__ == "__main__":
    phases = {f.__name__: f for f in (check, disable_pr, disable, purge, repository)}
    if len(sys.argv) != 2 or sys.argv[1] not in phases:
        fail(f"usage: removeapp.py {'|'.join(phases)}")
    phases[sys.argv[1]]()
