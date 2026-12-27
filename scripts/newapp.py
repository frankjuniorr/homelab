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
TITLE = (os.environ.get("NEWAPP_TITLE") or NAME).strip()
DESCRIPTION = os.environ.get("NEWAPP_DESCRIPTION", "").strip()
# the app type chooses the template: with a front end (default) or only an API
TEMPLATES = {"api-and-frontend": "go-app-template", "backend-only": "go-api-template"}
TYPE = os.environ.get("NEWAPP_TYPE") or "api-and-frontend"
TEMPLATE = TEMPLATES.get(TYPE, "")
BACKEND_ONLY = TYPE == "backend-only"
DATABASE = os.environ.get("NEWAPP_DATABASE") == "true"
BUCKET = os.environ.get("NEWAPP_BUCKET") == "true"
PRIVATE = os.environ.get("NEWAPP_PRIVATE") == "true"
PULL_ITEM = "GitHub - GHCR pull"   # classic token with read:packages, to pull private images


# --- log --------------------------------------------------------------------------------------------------------
# What shows in the Kestra execution log: step() opens a task, info() says what is about to happen, done() and
# skip() say how it ended.
def log(icon, message):
    print(f"{icon} {message}", flush=True)


def step(title, detail):
    log("▶️", f"{title}\n   {detail}")


def info(message):
    log("🔹", message)


def done(message):
    log("✅", message)


def skip(message):
    log("⏭️", message)


def warn(message):
    log("⚠️", message)


def fail(message):
    print(f"❌ ERRO: {message}", flush=True)
    sys.exit(1)


def run(argv, stdin=None, check=True, cwd=None, env=None, show=False):
    # show: the command writes straight to the log while it runs, instead of being collected
    r = subprocess.run(argv, input=stdin, stdout=None if show else subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                       timeout=900, cwd=cwd, env=env)
    if check and r.returncode:
        fail(f"{argv[0]} {argv[1] if len(argv) > 1 else ''}: {(r.stderr or r.stdout or '').strip()[-500:]}")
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
        fail(f'item "{item}" não encontrado no cofre "{VAULT}" do 1Password')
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
    step("Verificações antes de criar o app",
         "Confere nome, template, repositório, pasta no homelab e credenciais. Nada é alterado nesta etapa.")
    info(f'App "{NAME}" (título "{TITLE}"), banco PostgreSQL: {"sim" if DATABASE else "não"}, '
         f'bucket S3: {"sim" if BUCKET else "não"}, tipo: {"só backend" if BACKEND_ONLY else "API e front-end"}')
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", NAME):
        fail("name: letras minúsculas, números e '-', de 2 a 31 caracteres, começando por letra")
    if TYPE not in TEMPLATES:
        fail(f"tipo de app desconhecido: {TYPE} (use {' ou '.join(TEMPLATES)})")
    info("Lendo o token do GitHub no 1Password")
    env = github()
    info(f"Conferindo se {OWNER}/{TEMPLATE} é um template com o tópico {TOPIC}")
    template = api(env, f"repos/{OWNER}/{TEMPLATE}", missing_ok=True)
    if not template or not template.get("is_template") or TOPIC not in template.get("topics", []):
        fail(f"{TEMPLATE} não é um template com o tópico {TOPIC}")
    info(f"Conferindo se o nome {OWNER}/{NAME} está livre no GitHub")
    repo = api(env, f"repos/{OWNER}/{NAME}", missing_ok=True)
    if repo and (repo.get("template_repository") or {}).get("name") != TEMPLATE:
        fail(f"o repositório {OWNER}/{NAME} já existe e não foi criado a partir de {TEMPLATE}")
    if repo and repo["private"] != PRIVATE:
        fail(f"o repositório {OWNER}/{NAME} já existe e é {'privado' if repo['private'] else 'público'}")
    if PRIVATE:
        secret(PULL_ITEM)
    info(f"Baixando o repositório {REPO} para conferir se a pasta k8s/{NAME} está livre")
    with tempfile.TemporaryDirectory() as tmp:
        work = clone(env, REPO, pathlib.Path(tmp) / "homelab")
        if (work / f"k8s/{NAME}").exists() and not app_listed(env, work):
            fail(f"a pasta k8s/{NAME} já existe no repositório homelab")
    if DATABASE or BUCKET:
        info("Conferindo as credenciais de PostgreSQL e Garage no 1Password")
        secret("PostgreSQL provisioner", "password")
        secret("Garage admin token")
    done(f"Tudo certo para criar {NAME} a partir de {TEMPLATE}"
         + ("" if repo is None else " (o repositório já existe e será reaproveitado)"))


def repo():
    step("Repositório do app", "Cria o repositório a partir do template, troca nome e descrição e prepara o deploy.")
    env = github()
    full = f"{OWNER}/{NAME}"
    if api(env, f"repos/{full}", missing_ok=True) is None:
        info(f"Criando o repositório {'privado' if PRIVATE else 'público'} {full} a partir de {TEMPLATE}")
        api(env, f"repos/{OWNER}/{TEMPLATE}/generate", "POST",
            {"owner": OWNER, "name": NAME, "description": DESCRIPTION[:300], "private": PRIVATE})
        done(f"Repositório {full} criado")
    else:
        skip(f"O repositório {full} já existe: mantido")
    info("Esperando o GitHub copiar o conteúdo do template para a branch main")
    for _ in range(30):   # the content of a generated repository arrives a few seconds later
        if api(env, f"repos/{full}/git/ref/heads/main", missing_ok=True):
            break
        time.sleep(4)
    info(f'Trocando "{TEMPLATE}" pelo nome, título e descrição do app nos arquivos')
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
            new = text.replace(TEMPLATE, NAME).replace("Go App Template", TITLE).replace("Go API Template", TITLE)
            if DESCRIPTION:
                new = new.replace("Replace this with the mini bio of the app, told from inside its own universe.",
                                  DESCRIPTION.replace("<", "&lt;").replace(">", "&gt;"))
            if new != text:
                path.write_text(new)
        if run(["git", "status", "--porcelain"], cwd=work).stdout.strip():
            run(["git", "add", "-A"], cwd=work)
            run(["git", *BOT, "commit", "-q", "-m", f"🎉 chore: start {NAME} from {TEMPLATE}"], cwd=work)
            run(["git", "push", "-q", "origin", "HEAD:main"], cwd=work, env=env)
            done("Arquivos ajustados e enviados para a main do app")
        else:
            skip("Os arquivos do app já estão com o nome certo: sem commit")
    token = secret("GitHub - Homelab Deploy Token", optional=True)
    if token:
        info("Gravando o secret HOMELAB_DEPLOY_TOKEN no repositório (usado pelo deploy automático)")
        run(["gh", "secret", "set", "HOMELAB_DEPLOY_TOKEN", "--repo", full], stdin=token, env=env)
    else:
        warn("Sem o item 'GitHub - Homelab Deploy Token' no cofre do Kestra: releases novos não vão publicar sozinhos")
    key = secret("OpenRouter - Release notes", optional=True)
    if key:
        info("Gravando o secret OPENROUTER_API_KEY no repositório (resumo por IA nas notas do release)")
        run(["gh", "secret", "set", "OPENROUTER_API_KEY", "--repo", full], stdin=key, env=env)
    else:
        warn("Sem o item 'OpenRouter - Release notes' no cofre do Kestra: as notas do release saem só com os commits")
    info("Ligando os alertas de vulnerabilidade do repositório")
    api(env, f"repos/{full}/vulnerability-alerts", "PUT", missing_ok=True)
    done(f"Repositório pronto: https://github.com/{full}")
    out(repository=f"https://github.com/{full}")


def release():
    step("Tag e imagem", f"Cria a tag v{VERSION} no repositório do app e espera o GitHub Actions publicar a imagem.")
    env = github()
    full = f"{OWNER}/{NAME}"
    if api(env, f"repos/{full}/git/ref/tags/v{VERSION}", missing_ok=True) is None:
        sha = api(env, f"repos/{full}/git/ref/heads/main")["object"]["sha"]
        api(env, f"repos/{full}/git/refs", "POST", {"ref": f"refs/tags/v{VERSION}", "sha": sha})
        done(f"Tag v{VERSION} criada em {full}: o GitHub Actions começa a construir a imagem")
    else:
        skip(f"A tag v{VERSION} já existe em {full}: reaproveitada")
    info("Acompanhando o workflow release.yml (limite de 25 minutos)")
    for attempt in range(100):
        # only the run of this tag: right after it is created, the latest run is still the previous release
        runs = api(env, f"repos/{full}/actions/workflows/release.yml/runs?branch=v{VERSION}&per_page=1", missing_ok=True)
        latest = (runs or {}).get("workflow_runs") or [None]
        if latest[0] and latest[0]["status"] == "completed":
            if latest[0]["conclusion"] != "success":
                fail(f"o release falhou: {latest[0]['html_url']} (corrija e use Restart nesta execução)")
            done("Workflow de release terminou com sucesso")
            break
        waiting(attempt, f"Esperando o GitHub Actions construir a imagem {VERSION} de {NAME}",
                latest[0]["html_url"] if latest[0] else f"https://github.com/{full}/actions")
        time.sleep(15)
    else:
        fail("o release não terminou em 25 minutos")
    info(f"Conferindo se a imagem ghcr.io/{full}:{VERSION} pode ser baixada pelo cluster")
    # a private image is checked with the same token the cluster pulls it with
    private = api(env, f"repos/{full}")["private"]
    login = f'user = "{OWNER}:{secret(PULL_ITEM)}"\n' if private else ""
    token = run(["curl", "-sS", "-K", "-", f"https://ghcr.io/token?scope=repository:{full}:pull"], stdin=login).stdout
    code = run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "-K", "-", "-H",
                "Accept: application/vnd.oci.image.index.v1+json", f"https://ghcr.io/v2/{full}/manifests/{VERSION}"],
               stdin=f'header = "Authorization: Bearer {json.loads(token).get("token", "")}"\n').stdout
    if code != "200":
        fail(f"ghcr.io/{full}:{VERSION} " + (f'não pode ser lida com o token "{PULL_ITEM}" (HTTP {code})' if private
             else f"não é pública (HTTP {code}): torne o pacote público e use Restart"))
    done(f"Imagem ghcr.io/{full}:{VERSION} publicada")


# --- pull request descriptions -----------------------------------------------------------------------------------
# what each file of an app is (matched by the end of the path)
PR_FILES = {
    "apps.yaml": "lista de apps, a fonte da verdade",
    "Chart.yaml": "chart Helm, baseado no chart comum `k8s/charts/app`",
    "values.yaml": "imagem, endereço, recursos e variáveis",
    "templates/app.yaml": "Deployment, Service e rota no gateway",
    "templates/namespace.yaml": "namespace do app",
    "templates/secret.sealed.yaml": "conexões do app, cifradas (SealedSecret)",
    "templates/pull.sealed.yaml": "token para baixar a imagem privada, cifrado (SealedSecret)",
}


def changed_files(work, branch):
    """(status, path) of what the branch changes over main: A added, M modified, D deleted."""
    lines = run(["git", "diff", "--name-status", "--no-renames", f"origin/main...{branch}"], cwd=work).stdout.splitlines()
    return [tuple(line.split("\t", 1)) for line in lines]


def pr_markdown(flow, heading, rows, changes, alert, quote="", checks=(), steps=(), cancel=True):
    """Markdown description shared by the pull requests the flows open. `alert` is (kind, text)."""
    icons = {"A": "➕", "D": "➖"}

    def describe(path):
        if path.startswith("k8s/apps/"):
            return "aplicação do Argo CD"
        return next((what for end, what in PR_FILES.items() if path.endswith(end)), "")

    parts = [f"## {heading}"]
    if quote:
        parts.append("\n".join(f"> {line}" for line in quote.splitlines()))
    parts.append("### 📋 Ficha\n\n| Campo | Valor |\n| --- | --- |\n" + "\n".join(f"| {key} | {value} |" for key, value in rows))
    parts.append("### 📦 Arquivos\n\n➕ novo · ✏️ alterado · ➖ removido\n\n" + "\n".join(
        f"- {icons.get(status, '✏️')} `{path}`" + (f": {describe(path)}" if describe(path) else "") for status, path in changes))
    parts.append(f"> [!{alert[0]}]\n> {alert[1]}")
    if checks:
        parts.append("### 🔎 Para revisar\n\n" + "\n".join(f"- [ ] {check}" for check in checks))
    if steps:
        parts.append("### ⏭️ Próximos passos\n\n" + "\n".join(f"{i}. {step_}" for i, step_ in enumerate(steps, 1))
                     + ("\n\nPara desistir: **Kill** na execução e fechar este PR." if cancel else ""))
    parts.append(f"---\n<sub>🤖 Aberto automaticamente pelo flow <code>{flow}</code> do Kestra.</sub>")
    return "\n\n".join(parts) + "\n"


def repository_link(private=False):
    return f"[{OWNER}/{NAME}](https://github.com/{OWNER}/{NAME})" + (" 🔒 privado" if private else " 🌍 público")


def pr_body(changes):
    """Description of the pull request that adds the app."""
    yes_no = lambda on: "✅ sim" if on else "➖ não"
    checks = ["Nome, título e descrição estão certos (o nome vira repositório e endereço)",
              f"CPU e memória em `k8s/{NAME}/values.yaml` fazem sentido"]
    if any("sealed" in path for _, path in changes):
        checks.append("Os arquivos `*.sealed.yaml` só têm valores cifrados")
    return pr_markdown(
        "create-app", f"🚀 Novo app: {TITLE}", quote=DESCRIPTION,
        rows=[("Nome", f"`{NAME}`"),
              ("Tipo", "⚙️ só back-end (API)" if BACKEND_ONLY else "🖥️ API e front-end"),
              ("Repositório", repository_link(PRIVATE)),
              ("Template", f"[`{TEMPLATE}`](https://github.com/{OWNER}/{TEMPLATE})"),
              ("Endereço (após o release)", f"`https://{NAME}.{DOMAIN}`"),
              ("🐘 Banco PostgreSQL", yes_no(DATABASE)),
              ("🪣 Bucket S3 (Garage)", yes_no(BUCKET))],
        changes=changes,
        alert=("NOTE", "**Nada é publicado com este merge.** O app só vai para o cluster no primeiro release, pelo flow `release-app`."),
        checks=checks,
        steps=["**Aprovar:** clicar em **Resume** na execução do `create-app`, no Kestra. O flow junta este PR e registra o app na wiki.",
               f"**Desenvolver:** o código fica em [{OWNER}/{NAME}](https://github.com/{OWNER}/{NAME}).",
               "**Publicar:** rodar o flow `release-app`."])


def chart():
    step("Pull request no homelab",
         "Gera chart, banco, bucket e secrets do app em um branch e abre o PR. Nada é publicado no cluster.")
    env = github()
    branch = f"app/{NAME}"
    info(f"Preparando o branch {branch} do repositório {REPO}")
    with tempfile.TemporaryDirectory() as tmp:
        work = clone(env, REPO, pathlib.Path(tmp) / "homelab")
        if run(["git", "ls-remote", "--exit-code", "origin", branch], cwd=work, env=env, check=False).returncode == 0:
            run(["git", "checkout", "-q", branch], cwd=work)
        else:
            run(["git", "checkout", "-q", "-b", branch], cwd=work)
        argv = [sys.executable, "-u", str(CODE / "scripts/app.py"), "new", NAME, "--title", TITLE, "--description", DESCRIPTION,
                "--image", f"ghcr.io/{OWNER}/{NAME}", "--version", VERSION, "--unpublished"]
        argv += ["--database"] * DATABASE + ["--bucket"] * BUCKET + ["--private"] * PRIVATE + ["--backend-only"] * BACKEND_ONLY
        engine = dict(os.environ, APP_ROOT=str(work), APP_IN_CLUSTER="1", HOMELAB_DOMAIN=DOMAIN)
        if BUCKET:
            engine["GARAGE_ADMIN_TOKEN"] = secret("Garage admin token")
        if PRIVATE:
            engine["GHCR_PULL_TOKEN"] = secret(PULL_ITEM)
        info("Gerando os arquivos e os recursos do app (scripts/app.py)")
        run(argv, env=engine, show=True)
        run(["git", "add", "-A"], cwd=work)   # fresh clone; an unpublished app has no Argo CD file yet
        if run(["git", "status", "--porcelain"], cwd=work).stdout.strip():
            info("Procurando segredos nos arquivos gerados antes do commit")
            run([sys.executable, "-u", str(CODE / "scripts/check-secrets.py")], cwd=work,
                env=dict(os.environ, CHECK_SECRETS_NO_VAULT="1"), show=True)
            run(["git", *BOT, "commit", "-q", "-m", f"✨ feat(k8s): add the {NAME} app"], cwd=work)
            run(["git", "push", "-q", "origin", branch], cwd=work, env=env)
            done(f"Commit enviado para o branch {branch}")
        else:
            skip("Nenhum arquivo mudou neste branch: sem commit novo")
        ahead = run(["git", "rev-list", "--count", f"origin/main..{branch}"], cwd=work).stdout.strip()
        changes = changed_files(work, branch)
    if ahead == "0":
        skip("A main do homelab já tem este app: não há PR para abrir")
        return out(pull_request="")
    url = run(["gh", "pr", "list", "--repo", REPO, "--head", branch, "--json", "url", "-q", ".[0].url"], env=env).stdout.strip()
    if not url:
        info("Abrindo o pull request")
        url = run(["gh", "pr", "create", "--repo", REPO, "--base", "main", "--head", branch,
                   "--title", f"✨ feat(k8s): add the {NAME} app",
                   "--body", pr_body(changes)],
                  env=env).stdout.strip()
    done(f"Pull request pronto para revisão: {url}")
    out(pull_request=url)


def merge():
    step("Merge do pull request", "Junta na main o PR aprovado. O app só vai para o cluster no release-app.")
    env = github()
    url = os.environ.get("NEWAPP_PR", "")
    if url:
        state = run(["gh", "pr", "view", url, "--json", "state", "-q", ".state"], env=env).stdout.strip()
        if state == "OPEN":
            info(f"Fazendo o squash merge de {url}")
            run(["gh", "pr", "merge", url, "--squash", "--delete-branch"], env=env)
            done("PR juntado na main")
        elif state != "MERGED":
            fail(f"o PR {url} está {state}: não dá para juntar")
        else:
            skip(f"O PR {url} já estava juntado")
    else:
        skip("Não há PR para juntar")
    done(f"App preparado: desenvolva em https://github.com/{OWNER}/{NAME} e publique com o flow release-app")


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
        warn("Startpage não atualizada: os links mudaram durante a gravação")
    except (Exception, SystemExit) as error:   # SystemExit: fail() of a helper called by change
        warn(f"Startpage não atualizada: {error}")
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
        done(f"Plane: card '{card}' criado como Done no board {board}")
    else:
        skip(f"Plane: o card '{card}' já existe")
    name = f"App - {TITLE}"
    identifier = re.sub(r"[^A-Z0-9]", "", NAME.upper())[:10]
    if not any(p["name"] == name or p["identifier"] == identifier for p in projects):
        http(f"{base}/projects/", key, {"name": name, "identifier": identifier,
                                         "description": f"{DESCRIPTION}\n\nProject {MARK.format('o')}."})
        done(f"Plane: projeto '{name}' criado")
    else:
        skip(f"Plane: já existe um projeto '{name}' ou com o identificador {identifier}")


def register_wiki(repository):
    key = wiki_key()
    data = ", ".join(x for x, on in (("banco PostgreSQL", DATABASE), ("bucket no Garage", BUCKET)) if on) or "nenhum"
    concept = ("## 🔌 Só backend\n\nAPI sem front-end: não tem páginas, logomarca nem identidade visual." if BACKEND_ONLY
               else "## 🎯 Conceito\n\nA preencher: universo metafórico, estética e logomarca.")
    pages = {
        f"homelab/servicos/{NAME}": (TITLE, f"{DESCRIPTION}\n\n## ☸️ No cluster\n\n- Publicado pelo flow `release-app`; endereço `https://{NAME}.<domain>`, chart `k8s/{NAME}` (gerado de `apps.yaml`).\n"
                                            f"- Repositório: [{OWNER}/{NAME}]({repository}), criado do template `{TEMPLATE}`.\n- Dados: {data}.\n"),
        f"apps/{NAME}/visao-geral": (f"{TITLE}: visão geral", f"{DESCRIPTION}\n\n{concept}\n\n"
                                                              f"## 🔗 Links\n\n- [Serviço no homelab](/homelab/servicos/{NAME})\n- [Repositório]({repository})\n"),
    }
    for path, (title, content) in pages.items():
        if not wiki_tool(key, "get_page", {"path": path}).get("isError"):
            skip(f"Wiki: a página {path} já existe")
            continue
        content = f"> [!NOTE]\n> Página {MARK.format('a')}.\n\n{content}"
        result = wiki_tool(key, "create_page", {"path": path, "title": title, "content": content, "reason": "Criada pelo flow create-app."})
        if result.get("isError"):
            fail(f"wiki {path}: {result['content'][0]['text'][:300]}")
        done(f"Wiki: página {path} criada")


# --- FreshRSS ----------------------------------------------------------------------------------------------------
FEED_CATEGORY = "📦 Repositories"


def freshrss():
    """(call, subscriptions) on the Google Reader API of FreshRSS, or None when it is not configured."""
    item = lambda field: secret("FreshRSS API", field, optional=True)
    base, user, password = item("url"), item("username"), item("credential")
    if not (base and user and password):
        warn('Sem o item "FreshRSS API" no cofre do Kestra: o feed de releases não foi alterado')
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
        skip("FreshRSS: o feed de releases já está assinado")
        return
    token = call("/token").strip()
    call("/subscription/quickadd", {"quickadd": feed_url(), "T": token})
    added = next((s for s in subscriptions() if s["url"] == feed_url()), None)
    if not added:
        fail(f"FreshRSS: o feed {feed_url()} não foi assinado")
    call("/subscription/edit", {"ac": "edit", "s": added["id"], "a": f"user/-/label/{FEED_CATEGORY}", "T": token})
    done(f"FreshRSS: feed de releases assinado na categoria '{FEED_CATEGORY}'")


def register():
    step("Registro do app", "Cria as páginas na wiki, o card e o projeto no Plane e assina o feed de releases.")
    repository = f"https://github.com/{OWNER}/{NAME}"
    info("Criando as páginas do app na Wiki.js")
    register_wiki(repository)
    info("Registrando o app no Plane")
    register_plane(repository, os.environ.get("NEWAPP_PR", ""))
    if not PRIVATE:   # the releases feed of a private repository needs a login
        info("Assinando o feed de releases no FreshRSS")
        register_feed()
    else:
        skip("Repositório privado: o feed de releases precisa de login e não é assinado")
    done("Registro concluído")
    info("Falta fazer à mão: " + ("" if BACKEND_ONLY else "conceito, identidade visual e logo; texto da página Sobre; ")
         + "plano de implementação e cards.")


if __name__ == "__main__":
    phases = {f.__name__: f for f in (check, repo, release, chart, merge, register)}
    if len(sys.argv) != 2 or sys.argv[1] not in phases:
        fail(f"usage: newapp.py {'|'.join(phases)}")
    phases[sys.argv[1]]()
