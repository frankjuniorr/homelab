#!/usr/bin/env python3
"""Phases of the "remove app" Kestra flow (k8s/kestra/flows/remove-app.yaml).

check -> disable_pr -> [approval in Kestra] -> disable -> purge -> unregister -> repository
`disable` takes the app off the cluster and keeps its data; `delete` mode also destroys database, bucket, key and
1Password item. Only apps listed in apps.yaml can be removed. Inputs come from REMOVE_* variables.
"""
import datetime, json, os, pathlib, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import newapp
from newapp import BOT, CODE, MARK, OWNER, REPO, WIKI, api, clone, fail, github, http, out, run, secret

NAME = os.environ.get("REMOVE_NAME", "")
MODE = os.environ.get("REMOVE_MODE", "disable")
CONFIRM = os.environ.get("REMOVE_CONFIRM", "")
DELETE_REPOSITORY = os.environ.get("REMOVE_REPOSITORY") == "true"
newapp.NAME = NAME


def entry(work):
    """The app's lines in apps.yaml, or None."""
    import yaml
    return (yaml.safe_load((work / "apps.yaml").read_text()) or {}).get("apps", {}).get(NAME)


def listed(env):
    with tempfile.TemporaryDirectory() as tmp:
        return entry(clone(env, REPO, pathlib.Path(tmp) / "homelab")) is not None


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


def wiki_pages(key):
    """(path, page, made by create-app) of the pages register creates that exist."""
    found = []
    for path in newapp.wiki_paths(NAME):
        result = newapp.wiki_tool(key, "get_page", {"path": path})
        if result.get("isError"):
            continue
        text = "".join(c.get("text", "") for c in result["content"])
        found.append((path, json.loads(result["content"][0]["text"]), MARK.format("a") in text))
    return found


def plane_project(base, key):
    """The app's Plane project made by create-app, or None."""
    identifier = "".join(c for c in NAME.upper() if c.isalnum())[:10]
    for p in http(f"{base}/projects/", key)["results"]:
        if p["identifier"] == identifier and MARK.format("o") in (p.get("description") or ""):
            return p
    return None


def check():
    if MODE not in ("disable", "delete"):
        fail("mode: disable or delete")
    env = github()
    with tempfile.TemporaryDirectory() as tmp:
        app = entry(clone(env, REPO, pathlib.Path(tmp) / "homelab"))
    if app is None:
        # a delete that failed half way: the app already left apps.yaml, what create-app marked is still to be removed
        if MODE != "delete" or not (any(ours for _, _, ours in wiki_pages(newapp.wiki_key()))
                                    or plane_project(*newapp.plane()[:2])
                                    or (api(env, f"repos/{OWNER}/{NAME}", missing_ok=True) or {}).get("template_repository")):
            fail(f"{NAME} is not in apps.yaml: only apps created from it can be removed")
        print(f"{NAME} already left apps.yaml: finishing the removal of what is left")
        app = {}
    if MODE == "delete":
        if CONFIRM != NAME:
            fail("to delete, type the app name in the confirmation field")
        data = [x for x, on in (("database", app.get("database")), ("bucket", app.get("bucket"))) if on]
        print(f"DELETE will destroy: {', '.join(data) or 'no data'}; the repository is asked at approval")
        for path, _, ours in wiki_pages(newapp.wiki_key()):
            print(f"wiki page {path}: {'will be deleted' if ours else 'kept (not made by create-app)'}")
        base, key, _ = newapp.plane()
        project = plane_project(base, key)
        if project:
            cards = http(f"{base}/projects/{project['id']}/issues/?per_page=100", key).get("total_count", "?")
            print(f"plane project '{project['name']}': will be DELETED with its {cards} card(s)")
    else:
        print("DISABLE takes the app off the cluster and keeps its data")


def disable_pr():
    env = github()
    if not listed(env):
        print(f"{NAME} is not in apps.yaml anymore: nothing to disable")
        return out(pull_request="")
    with tempfile.TemporaryDirectory() as tmp:
        url = branch_with(env, tmp, f"app/{NAME}-disable", ["disable", NAME], f"🔧 chore: disable the {NAME} app",
                          f"Takes {NAME} off the cluster; its data is kept. Opened by the Kestra flow remove-app.")
    print(f"pull request: {url}" if url else "already disabled on main")
    out(pull_request=url)


def startpage_unlink():
    def remove(links):
        kept = [link for link in links if link["id"] != NAME]
        return kept if len(kept) < len(links) else None

    if newapp.startpage_links(remove):
        print(f"startpage: link of {NAME} removed")


def disable():
    env = github()
    merge(env, os.environ.get("REMOVE_PR", ""))
    for attempt in range(60):   # Argo CD polls main every 3 minutes
        r = run(["kubectl", "get", "deployment", "-n", NAME, "-o", "name"], check=False)
        if r.returncode == 0 and not r.stdout.strip():
            print(f"{NAME} is off the cluster")
            startpage_unlink()
            return
        newapp.waiting(attempt, f"Esperando o Argo CD remover o app {NAME} do cluster", newapp.argocd("root"))
        time.sleep(15)
    fail(f"{NAME} is still running after 15 minutes; check the root app in Argo CD")


def purge():
    if MODE != "delete":
        print("mode disable: data kept")
        return out(pull_request="")
    env = github()
    if not listed(env):
        print(f"{NAME} is not in apps.yaml anymore: data already removed")
        return out(pull_request="")
    final = pathlib.Path.cwd() / "purged"   # kept as an output file of the execution
    with tempfile.TemporaryDirectory() as tmp:
        url = branch_with(env, tmp, f"app/{NAME}-purge", ["purge", NAME, "--confirm", CONFIRM],
                          f"🔥 chore: purge the {NAME} app",
                          f"Data of {NAME} destroyed by the Kestra flow remove-app; this removes its files.",
                          {"GARAGE_ADMIN_TOKEN": secret("Garage admin token"), "APP_PURGE_DIR": str(final)})
    merge(env, url)
    out(pull_request=url)


def unsubscribe_feed():
    api_ = newapp.freshrss()
    if not api_:
        return
    call, subscriptions = api_
    for feed in subscriptions():
        if feed["url"] == newapp.feed_url():
            call("/subscription/edit", {"ac": "unsubscribe", "s": feed["id"], "T": call("/token").strip()})
            print("freshrss: release feed removed")


def unregister():
    """The opposite of create-app's register: Plane project and wiki pages."""
    today = datetime.date.today().isoformat()
    auth = newapp.wiki_key()
    pages = wiki_pages(auth)
    if MODE == "delete" and pages:
        site = http(f"{WIKI}/_api/sites/current", auth)["id"]
    for path, page, ours in pages:
        if not ours:
            print(f"wiki: {path} kept (not made by create-app)")
        elif MODE == "delete":
            http(f"{WIKI}/_api/sites/{site}/pages/{page['id']}", auth, method="DELETE")
            print(f"wiki: {path} deleted")
        else:
            mark = f"Página {MARK.format('a')}."
            result = newapp.wiki_tool(auth, "update_page", {
                "path": path, "baseVersionId": page["versionId"], "reason": "App desativado pelo flow remove-app.",
                "edits": [{"oldText": mark, "newText": f"{mark}\n> **App desativado em {today}.**"}]})
            print(f"wiki: {path} " + ("not marked: " + result["content"][0]["text"][:200] if result.get("isError") else "marked as disabled"))

    if MODE == "delete":
        unsubscribe_feed()
    base, key, item = newapp.plane()
    project = plane_project(base, key)
    if not project:
        print("plane: no project made by create-app")
    elif MODE == "delete":
        http(f"{base}/projects/{project['id']}/", key, method="DELETE")
        print(f"plane: project '{project['name']}' deleted")
    else:
        http(f"{base}/projects/{project['id']}/archive/", key, method="POST")
        print(f"plane: project '{project['name']}' archived")
    if MODE == "delete":   # the card stays as history, cancelled
        homelab = next(p for p in http(f"{base}/projects/", key)["results"] if p["identifier"] == item("board"))["id"]
        issues = http(f"{base}/projects/{homelab}/issues/?per_page=100&order_by=-created_at", key)["results"]
        states = http(f"{base}/projects/{homelab}/states/", key)["results"]
        for issue in issues:
            if issue["name"] == f"Novo app: {NAME}":
                http(f"{base}/projects/{homelab}/issues/{issue['id']}/", key,
                     {"state": next(s["id"] for s in states if s["group"] == "cancelled")}, method="PATCH")
                print("plane: 'new app' card cancelled")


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


if __name__ == "__main__":
    phases = {f.__name__: f for f in (check, disable_pr, disable, purge, unregister, repository)}
    if len(sys.argv) != 2 or sys.argv[1] not in phases:
        fail(f"usage: removeapp.py {'|'.join(phases)}")
    phases[sys.argv[1]]()
