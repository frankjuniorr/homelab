#!/usr/bin/env python3
"""Phases of the "create app" Kestra flow (k8s/kestra/flows/create-app.yaml).

check -> repo -> chart (pull request) -> [approval in Kestra] -> merge -> register
No release and no deploy here: the app is prepared and stays unpublished until the release-app flow.
Every phase can run again: what already exists is kept. Inputs come from NEWAPP_* variables, credentials from
1Password (vault "Homelab | Kestra") and are never printed. Templates are only used, never created: any repository
of the owner marked as template with the topic `homelab-app`.
"""
import datetime, json, os, pathlib, re, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request

OWNER = "frankjuniorr"
REPO = f"{OWNER}/homelab"
TOPIC = "homelab-app"
VERSION = "0.1.0"
DOMAIN = os.environ.get("HOMELAB_DOMAIN", "frank.lab.io")
VAULT = "Homelab | Kestra"
CODE = pathlib.Path(__file__).resolve().parent.parent
WIKI = "http://wikijs.wikijs.svc:3000"   # inside the cluster: the token never leaves it
STARTPAGE = "http://startpage-api.startpage.svc:8080"   # no authentication, reachable from the Kestra pod
# Marks what create-app made: remove-app only touches pages and Plane projects that carry it.
MARK = "criad{} pelo flow `create-app`"
BOT = ["-c", "user.name=homelab-kestra[bot]", "-c", "user.email=homelab-kestra@users.noreply.github.com"]

NAME = os.environ.get("NEWAPP_NAME", "")
TITLE = os.environ.get("NEWAPP_TITLE") or NAME
DESCRIPTION = os.environ.get("NEWAPP_DESCRIPTION", "")
TEMPLATE = os.environ.get("NEWAPP_TEMPLATE", "")
DATABASE = os.environ.get("NEWAPP_DATABASE") == "true"
BUCKET = os.environ.get("NEWAPP_BUCKET") == "true"
PRIVATE = os.environ.get("NEWAPP_PRIVATE") == "true"
PULL_ITEM = "GitHub - GHCR pull"   # classic token with read:packages, to pull private images


def fail(message):
    print(f"ERROR: {message}")
    sys.exit(1)


def run(argv, stdin=None, check=True, cwd=None, env=None, show=False):
    r = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=900, cwd=cwd, env=env)
    if show and r.stdout.strip():
        print(r.stdout.strip())
    if check and r.returncode:
        fail(f"{argv[0]} {argv[1] if len(argv) > 1 else ''}: {(r.stderr or r.stdout).strip()[-500:]}")
    return r


def waiting(minute, message, link):
    """Prints what a loop is waiting for: at the start and then once a minute (`minute` counts 15 s rounds)."""
    if minute % 4 == 0:
        print(f"⏳ {message}" + (f" ({minute // 4} min)" if minute else "") + f"\n   Acompanhe em: {link}", flush=True)


def argocd(app):
    return f"https://argocd.{DOMAIN}/applications/argocd/{app}"


def out(**values):
    print("::" + json.dumps({"outputs": values}) + "::")


def secret(item, field="credential", optional=False):
    r = run(["op", "item", "get", item, "--vault", VAULT, "--fields", field, "--reveal"], check=False)
    if r.returncode:
        if optional:
            return None
        fail(f'1Password item "{item}" not found in the vault "{VAULT}"')
    return r.stdout.strip()


# --- GitHub ------------------------------------------------------------------------------------------------------
def github():
    """Environment for gh and git with the app factory token."""
    env = dict(os.environ, GH_TOKEN=secret("GitHub - Kestra app factory"), GH_PROMPT_DISABLED="1")
    run(["gh", "auth", "setup-git"], env=env)
    return env


def api(env, path, method="GET", body=None, missing_ok=False):
    r = run(["gh", "api", "-X", method, path] + (["--input", "-"] if body else []),
            stdin=json.dumps(body) if body else None, env=env, check=False)
    if r.returncode:
        if missing_ok and ("HTTP 404" in r.stderr or "HTTP 409" in r.stderr):
            return None
        fail(f"GitHub {method} {path}: {r.stderr.strip()[-400:]}")
    return json.loads(r.stdout) if r.stdout.strip() else {}


def clone(env, repo, folder):
    run(["git", "clone", "-q", f"https://github.com/{repo}.git", str(folder)], env=env)
    return folder


def app_listed(env, folder):
    """Is the app already in apps.yaml on main?"""
    return re.search(rf"^  {re.escape(NAME)}:\s*$", (folder / "apps.yaml").read_text(), re.M) is not None


# --- phases ------------------------------------------------------------------------------------------------------
def check():
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", NAME):
        fail("name: lowercase letters, digits and '-', 2 to 31 characters, starting with a letter")
    env = github()
    template = api(env, f"repos/{OWNER}/{TEMPLATE}", missing_ok=True)
    if not template or not template.get("is_template") or TOPIC not in template.get("topics", []):
        fail(f"{TEMPLATE} is not a template with the topic {TOPIC}")
    repo = api(env, f"repos/{OWNER}/{NAME}", missing_ok=True)
    if repo and (repo.get("template_repository") or {}).get("name") != TEMPLATE:
        fail(f"the repository {OWNER}/{NAME} already exists and did not come from {TEMPLATE}")
    if repo and repo["private"] != PRIVATE:
        fail(f"the repository {OWNER}/{NAME} already exists and is {'private' if repo['private'] else 'public'}")
    if PRIVATE:
        secret(PULL_ITEM)
    with tempfile.TemporaryDirectory() as tmp:
        work = clone(env, REPO, pathlib.Path(tmp) / "homelab")
        if (work / f"k8s/{NAME}").exists() and not app_listed(env, work):
            fail(f"k8s/{NAME} already exists in the homelab repository")
    if DATABASE or BUCKET:
        secret("PostgreSQL provisioner", "password")
        secret("Garage admin token")
    print(f"ok: {NAME} from {TEMPLATE}" + ("" if repo is None else " (repository already exists, reusing it)"))


def repo():
    env = github()
    full = f"{OWNER}/{NAME}"
    if api(env, f"repos/{full}", missing_ok=True) is None:
        api(env, f"repos/{OWNER}/{TEMPLATE}/generate", "POST",
            {"owner": OWNER, "name": NAME, "description": DESCRIPTION[:300], "private": PRIVATE})
        print(f"repository {full} created from {TEMPLATE}")
    for _ in range(30):   # the content of a generated repository arrives a few seconds later
        if api(env, f"repos/{full}/git/ref/heads/main", missing_ok=True):
            break
        time.sleep(4)
    with tempfile.TemporaryDirectory() as tmp:
        work = clone(env, full, pathlib.Path(tmp) / "app")
        for path in work.rglob("*"):
            # workflows are left alone: they refer to the repository through the GitHub context
            if not path.is_file() or ".git" in path.parts or ".github" in path.parts or path.name == "LICENSE":
                continue
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            new = text.replace(TEMPLATE, NAME).replace("Go App Template", TITLE)
            if DESCRIPTION:
                new = new.replace("Replace this with the mini bio of the app, told from inside its own universe.",
                                  DESCRIPTION.replace("<", "&lt;").replace(">", "&gt;"))
            if new != text:
                path.write_text(new)
        if run(["git", "status", "--porcelain"], cwd=work).stdout.strip():
            run(["git", "add", "-A"], cwd=work)
            run(["git", *BOT, "commit", "-q", "-m", f"🎉 chore: start {NAME} from {TEMPLATE}"], cwd=work)
            run(["git", "push", "-q", "origin", "HEAD:main"], cwd=work, env=env)
    token = secret("GitHub - Homelab Deploy Token", optional=True)
    if token:
        run(["gh", "secret", "set", "HOMELAB_DEPLOY_TOKEN", "--repo", full], stdin=token, env=env)
    else:
        print("WARNING: no 'GitHub - Homelab Deploy Token' in the Kestra vault: new releases will not deploy by themselves")
    api(env, f"repos/{full}/vulnerability-alerts", "PUT", missing_ok=True)
    out(repository=f"https://github.com/{full}")


def release():
    env = github()
    full = f"{OWNER}/{NAME}"
    if api(env, f"repos/{full}/git/ref/tags/v{VERSION}", missing_ok=True) is None:
        sha = api(env, f"repos/{full}/git/ref/heads/main")["object"]["sha"]
        api(env, f"repos/{full}/git/refs", "POST", {"ref": f"refs/tags/v{VERSION}", "sha": sha})
        print(f"tag v{VERSION} pushed")
    for attempt in range(100):
        runs = api(env, f"repos/{full}/actions/workflows/release.yml/runs?per_page=1", missing_ok=True)
        latest = (runs or {}).get("workflow_runs") or [None]
        if latest[0] and latest[0]["status"] == "completed":
            if latest[0]["conclusion"] != "success":
                fail(f"release failed: {latest[0]['html_url']} (fix it, then restart this execution)")
            break
        waiting(attempt, f"Esperando o GitHub Actions construir a imagem {VERSION} de {NAME}",
                latest[0]["html_url"] if latest[0] else f"https://github.com/{full}/actions")
        time.sleep(15)
    else:
        fail("the release did not finish in 25 minutes")
    # a private image is checked with the same token the cluster pulls it with
    private = api(env, f"repos/{full}")["private"]
    login = f'user = "{OWNER}:{secret(PULL_ITEM)}"\n' if private else ""
    token = run(["curl", "-sS", "-K", "-", f"https://ghcr.io/token?scope=repository:{full}:pull"], stdin=login).stdout
    code = run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "-K", "-", "-H",
                "Accept: application/vnd.oci.image.index.v1+json", f"https://ghcr.io/v2/{full}/manifests/{VERSION}"],
               stdin=f'header = "Authorization: Bearer {json.loads(token).get("token", "")}"\n').stdout
    if code != "200":
        fail(f"ghcr.io/{full}:{VERSION} " + (f'cannot be read with the "{PULL_ITEM}" token (HTTP {code})' if private
             else f"is not public (HTTP {code}): make the package public and restart"))
    print(f"image ghcr.io/{full}:{VERSION} published")


def chart():
    env = github()
    branch = f"app/{NAME}"
    with tempfile.TemporaryDirectory() as tmp:
        work = clone(env, REPO, pathlib.Path(tmp) / "homelab")
        if run(["git", "ls-remote", "--exit-code", "origin", branch], cwd=work, env=env, check=False).returncode == 0:
            run(["git", "checkout", "-q", branch], cwd=work)
        else:
            run(["git", "checkout", "-q", "-b", branch], cwd=work)
        argv = [sys.executable, str(CODE / "scripts/app.py"), "new", NAME, "--title", TITLE, "--description", DESCRIPTION,
                "--image", f"ghcr.io/{OWNER}/{NAME}", "--version", VERSION, "--unpublished"]
        argv += ["--database"] * DATABASE + ["--bucket"] * BUCKET + ["--private"] * PRIVATE
        engine = dict(os.environ, APP_ROOT=str(work), APP_IN_CLUSTER="1", HOMELAB_DOMAIN=DOMAIN)
        if BUCKET:
            engine["GARAGE_ADMIN_TOKEN"] = secret("Garage admin token")
        if PRIVATE:
            engine["GHCR_PULL_TOKEN"] = secret(PULL_ITEM)
        run(argv, env=engine, show=True)
        run(["git", "add", "-A"], cwd=work)   # fresh clone; an unpublished app has no Argo CD file yet
        if run(["git", "status", "--porcelain"], cwd=work).stdout.strip():
            run([sys.executable, str(CODE / "scripts/check-secrets.py")], cwd=work,
                env=dict(os.environ, CHECK_SECRETS_NO_VAULT="1"), show=True)
            run(["git", *BOT, "commit", "-q", "-m", f"✨ feat(k8s): add the {NAME} app"], cwd=work)
            run(["git", "push", "-q", "origin", branch], cwd=work, env=env)
        ahead = run(["git", "rev-list", "--count", f"origin/main..{branch}"], cwd=work).stdout.strip()
    if ahead == "0":
        print("the homelab already has this app: nothing to merge")
        return out(pull_request="")
    url = run(["gh", "pr", "list", "--repo", REPO, "--head", branch, "--json", "url", "-q", ".[0].url"], env=env).stdout.strip()
    if not url:
        url = run(["gh", "pr", "create", "--repo", REPO, "--base", "main", "--head", branch,
                   "--title", f"✨ feat(k8s): add the {NAME} app",
                   "--body", f"Created by the Kestra flow from the template {TEMPLATE}: chart, Argo CD app"
                             f"{', database' if DATABASE else ''}{', bucket' if BUCKET else ''}. Nothing is deployed until its first release (flow release-app)."],
                  env=env).stdout.strip()
    print(f"pull request: {url}")
    out(pull_request=url)


def merge():
    env = github()
    url = os.environ.get("NEWAPP_PR", "")
    if url:
        state = run(["gh", "pr", "view", url, "--json", "state", "-q", ".state"], env=env).stdout.strip()
        if state == "OPEN":
            run(["gh", "pr", "merge", url, "--squash", "--delete-branch"], env=env)
            print(f"merged {url}")
        elif state != "MERGED":
            fail(f"{url} is {state}")
    print(f"prepared: develop in https://github.com/{OWNER}/{NAME} and publish with the release-app flow")


# --- Plane and Wiki.js -------------------------------------------------------------------------------------------
def http(url, key_header, body=None, method=None):
    headers = {**key_header, "Accept": "application/json, text/event-stream", "User-Agent": "homelab-kestra"}
    if body:   # Wiki.js answers 400 to a JSON content type with an empty body (DELETE)
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def startpage_links(change):
    """Saves what change(links) returns (None: nothing to do) as the Startpage links; True when saved.

    A Startpage problem only warns: it never fails a flow.
    """
    try:
        for _ in range(5):
            current = http(f"{STARTPAGE}/api/links", {})
            links = change(current["links"])
            if links is None:
                return False
            try:
                http(f"{STARTPAGE}/api/links", {}, {"revision": current["revision"], "links": links}, method="PUT")
                return True
            except urllib.error.HTTPError as error:
                if error.code != 409:   # 409: edited meanwhile, read again
                    raise
        print("WARNING: startpage not updated: the links kept changing")
    except (Exception, SystemExit) as error:   # SystemExit: fail() of a helper called by change
        print(f"WARNING: startpage not updated: {error}")
    return False


def wiki_key():
    return {"Authorization": f"Bearer {secret('Wiki.js API token')}"}


def wiki_tool(key, name, arguments):
    reply = http(f"{WIKI}/_mcp", key, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
    return reply.get("result", {"isError": True, "content": [{"text": str(reply.get("error"))}]})


def wiki_paths(name):
    return [f"homelab/servicos/{name}", f"apps/{name}/visao-geral"]


def plane():
    """Base URL, auth header and private fields (they are in 1Password, not in this repository)."""
    item = lambda field: secret("Plane API key", field)
    return f"https://api.plane.so/api/v1/workspaces/{item('workspace')}", {"X-API-Key": item("credential")}, item


def register_plane(repository, pull_request):
    base, key, item = plane()
    board, label, assignee = item("board"), item("label"), item("assignee")
    projects = http(f"{base}/projects/", key)["results"]
    homelab = next(p for p in projects if p["identifier"] == board)["id"]
    card = f"Novo app: {NAME}"
    issues = http(f"{base}/projects/{homelab}/issues/?per_page=100&order_by=-created_at", key)["results"]
    if not any(i["name"] == card for i in issues):
        states = http(f"{base}/projects/{homelab}/states/", key)["results"]
        labels = http(f"{base}/projects/{homelab}/labels/", key)["results"]
        members = http(f"{base}/projects/{homelab}/members/", key)
        today = datetime.date.today().isoformat()
        http(f"{base}/projects/{homelab}/issues/", key, {
            "name": card, "priority": "medium", "start_date": today, "target_date": today,
            "state": next(s["id"] for s in states if s["name"] == "Done"),
            "labels": [l["id"] for l in labels if l["name"] == label],
            "assignees": [m["id"] for m in members if m.get("display_name") == assignee],
            "description_html": f"<p>App criado pelo flow create-app: <a href=\"{repository}\">repositório</a>"
                                + (f", <a href=\"{pull_request}\">PR no homelab</a>" if pull_request else "") + ".</p>"})
        print(f"plane: card '{card}' created")
    name = f"App - {TITLE}"
    identifier = re.sub(r"[^A-Z0-9]", "", NAME.upper())[:10]
    if not any(p["name"] == name or p["identifier"] == identifier for p in projects):
        http(f"{base}/projects/", key, {"name": name, "identifier": identifier,
                                         "description": f"{DESCRIPTION}\n\nProject {MARK.format('o')}."})
        print(f"plane: project '{name}' created")


def register_wiki(repository):
    key = wiki_key()
    data = ", ".join(x for x, on in (("banco PostgreSQL", DATABASE), ("bucket no Garage", BUCKET)) if on) or "nenhum"
    pages = {
        f"homelab/servicos/{NAME}": (TITLE, f"{DESCRIPTION}\n\n## ☸️ No cluster\n\n- Publicado pelo flow `release-app`; endereço `https://{NAME}.<domain>`, chart `k8s/{NAME}` (gerado de `apps.yaml`).\n"
                                            f"- Repositório: [{OWNER}/{NAME}]({repository}), criado do template `{TEMPLATE}`.\n- Dados: {data}.\n"),
        f"apps/{NAME}/visao-geral": (f"{TITLE}: visão geral", f"{DESCRIPTION}\n\n## 🎯 Conceito\n\nA preencher: universo metafórico, estética e logomarca.\n\n"
                                                              f"## 🔗 Links\n\n- [Serviço no homelab](/homelab/servicos/{NAME})\n- [Repositório]({repository})\n"),
    }
    for path, (title, content) in pages.items():
        if not wiki_tool(key, "get_page", {"path": path}).get("isError"):
            continue
        content = f"> [!NOTE]\n> Página {MARK.format('a')}.\n\n{content}"
        result = wiki_tool(key, "create_page", {"path": path, "title": title, "content": content, "reason": "Criada pelo flow create-app."})
        if result.get("isError"):
            fail(f"wiki {path}: {result['content'][0]['text'][:300]}")
        print(f"wiki: {path} created")


# --- FreshRSS ----------------------------------------------------------------------------------------------------
FEED_CATEGORY = "📦 Repositories"


def freshrss():
    """(call, subscriptions) on the Google Reader API of FreshRSS, or None when it is not configured."""
    item = lambda field: secret("FreshRSS API", field, optional=True)
    base, user, password = item("url"), item("username"), item("credential")
    if not (base and user and password):
        print('WARNING: no "FreshRSS API" item in the Kestra vault: the release feed was not touched')
        return None

    def request(path, data=None, auth=None):
        req = urllib.request.Request(base + path, data=urllib.parse.urlencode(data).encode() if data else None,
                                     headers={"User-Agent": "homelab-kestra", **({"Authorization": f"GoogleLogin auth={auth}"} if auth else {})})
        with urllib.request.urlopen(req, timeout=60) as response:
            return response.read().decode()

    login = request("/accounts/ClientLogin", {"Email": user, "Passwd": password})
    auth = next(line.split("=", 1)[1] for line in login.splitlines() if line.startswith("Auth="))
    call = lambda path, data=None: request(f"/reader/api/0{path}", data, auth)
    return call, lambda: json.loads(call("/subscription/list?output=json"))["subscriptions"]


def feed_url():
    return f"https://github.com/{OWNER}/{NAME}/releases.atom"


def register_feed():
    api_ = freshrss()
    if not api_:
        return
    call, subscriptions = api_
    if any(s["url"] == feed_url() for s in subscriptions()):
        return
    token = call("/token").strip()
    call("/subscription/quickadd", {"quickadd": feed_url(), "T": token})
    added = next((s for s in subscriptions() if s["url"] == feed_url()), None)
    if not added:
        fail(f"freshrss: {feed_url()} was not subscribed")
    call("/subscription/edit", {"ac": "edit", "s": added["id"], "a": f"user/-/label/{FEED_CATEGORY}", "T": token})
    print(f"freshrss: release feed subscribed in '{FEED_CATEGORY}'")


def register():
    repository = f"https://github.com/{OWNER}/{NAME}"
    register_wiki(repository)
    register_plane(repository, os.environ.get("NEWAPP_PR", ""))
    if not PRIVATE:   # the releases feed of a private repository needs a login
        register_feed()
    print("Left to do by hand: concept, visual identity and logo; About page text; implementation plan and cards.")


if __name__ == "__main__":
    phases = {f.__name__: f for f in (check, repo, release, chart, merge, register)}
    if len(sys.argv) != 2 or sys.argv[1] not in phases:
        fail(f"usage: newapp.py {'|'.join(phases)}")
    phases[sys.argv[1]]()
