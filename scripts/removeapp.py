#!/usr/bin/env python3
"""Phases of the "remove app" Kestra flow (k8s/kestra/flows/remove-app.yaml).

check -> disable_pr -> [approval in Kestra] -> disable -> purge -> unregister -> repository
`disable` takes the app off the cluster and keeps its data; `delete` mode also destroys database, bucket, key and
1Password item. Only apps listed in apps.yaml can be removed. Inputs come from REMOVE_* variables.
"""
import datetime, json, os, pathlib, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import newapp
from newapp import BOT, CODE, MARK, OWNER, REPO, WIKI, api, clone, done, fail, github, http, info, out, run, secret, skip, step, warn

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
    """The app's lines in apps.yaml on main, or None."""
    with tempfile.TemporaryDirectory() as tmp:
        return entry(clone(env, REPO, pathlib.Path(tmp) / "homelab"))


def app_data(app):
    names = (("banco PostgreSQL", app.get("database")), ("bucket no Garage", app.get("bucket")))
    return ", ".join(name for name, on in names if on) or "nenhum"


def app_rows(app):
    return [("App", f"{app.get('title') or NAME} (`{NAME}`)"),
            ("Repositório", newapp.repository_link(app.get("private"))),
            ("Endereço", f"`https://{NAME}.{newapp.DOMAIN}`")]


def disable_body(app, changes):
    delete = MODE == "delete"
    alert = ("CAUTION", "**Modo delete:** depois do Resume, os dados do app são **destruídos** e não voltam por este flow.") if delete \
        else ("NOTE", "**Os dados são mantidos.** O app só sai do cluster; para trazer de volta, `just app-new " + NAME + "`.")
    return newapp.pr_markdown(
        "remove-app", f"{'🗑️ Remover' if delete else '⏸️ Desativar'} o app: {app.get('title') or NAME}",
        quote=app.get("description", ""),
        rows=app_rows(app) + [("Modo", f"`{MODE}`"), ("Dados", app_data(app) + (" (serão apagados)" if delete else " (mantidos)"))],
        changes=changes, alert=alert,
        checks=["É este o app que deve sair do ar", "O resumo da etapa `preflight` bate com o esperado"],
        steps=["**Aprovar:** clicar em **Resume** na execução do `remove-app`, no Kestra. O flow junta este PR.",
               "O Argo CD remove o app do cluster.",
               "O flow destrói os dados e apaga os registros do app." if delete else
               "O flow marca os registros do app como desativados."])


def purge_body(app, changes):
    rows = app_rows(app) + [("Dados destruídos", app_data(app))]
    if app.get("database"):
        rows.append(("Dump final do banco", "guardado no bucket privado `purged-apps` por 90 dias"))
    return newapp.pr_markdown(
        "remove-app", f"🔥 Apagar o app: {app.get('title') or NAME}", rows=rows, changes=changes,
        alert=("CAUTION", "**Os dados já foram destruídos.** Este PR só tira os arquivos do app e é juntado sozinho pelo flow."))


def engine_env(work, **extra):
    return dict(os.environ, APP_ROOT=str(work), APP_IN_CLUSTER="1", HOMELAB_DOMAIN=newapp.DOMAIN, **extra)


def branch_with(env, tmp, branch, argv, title, body, extra=None):
    """Runs an engine command on a branch of the homelab and opens (or reuses) its pull request; "" if no change.

    `body(work, changes)` writes the description from the branch.
    """
    work = clone(env, REPO, pathlib.Path(tmp) / "homelab")
    if run(["git", "ls-remote", "--exit-code", "origin", branch], cwd=work, env=env, check=False).returncode == 0:
        run(["git", "checkout", "-q", branch], cwd=work)
    else:
        run(["git", "checkout", "-q", "-b", branch], cwd=work)
    info("Alterando os arquivos e recursos do app (scripts/app.py)")
    run([sys.executable, "-u", str(CODE / "scripts/app.py"), *argv], env=engine_env(work, **(extra or {})), show=True)
    run(["git", "add", "-A"], cwd=work)
    if run(["git", "status", "--porcelain"], cwd=work).stdout.strip():
        info("Procurando segredos nos arquivos antes do commit")
        run([sys.executable, "-u", str(CODE / "scripts/check-secrets.py")], cwd=work,
            env=dict(os.environ, CHECK_SECRETS_NO_VAULT="1"), show=True)
        run(["git", *BOT, "commit", "-q", "-m", title], cwd=work)
        run(["git", "push", "-q", "origin", branch], cwd=work, env=env)
        done(f"Commit enviado para o branch {branch}")
    if run(["git", "rev-list", "--count", f"origin/main..{branch}"], cwd=work).stdout.strip() == "0":
        return ""
    text = body(work, newapp.changed_files(work, branch))
    url = run(["gh", "pr", "list", "--repo", REPO, "--head", branch, "--json", "url", "-q", ".[0].url"], env=env).stdout.strip()
    return url or run(["gh", "pr", "create", "--repo", REPO, "--base", "main", "--head", branch, "--title", title,
                       "--body", text], env=env).stdout.strip()


def merge(env, url):
    if url and run(["gh", "pr", "view", url, "--json", "state", "-q", ".state"], env=env).stdout.strip() == "OPEN":
        run(["gh", "pr", "merge", url, "--squash", "--delete-branch"], env=env)
        done(f"PR juntado na main: {url}")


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
    step("Verificações e resumo da remoção",
         f"Confere se {NAME} pode ser removido (modo {MODE}) e mostra o que vai acontecer. Nada é alterado.")
    if MODE not in ("disable", "delete"):
        fail("mode: disable or delete")
    env = github()
    info(f"Procurando {NAME} no apps.yaml da main")
    with tempfile.TemporaryDirectory() as tmp:
        app = entry(clone(env, REPO, pathlib.Path(tmp) / "homelab"))
    if app is None:
        # a delete that failed half way: the app already left apps.yaml, what create-app marked is still to be removed
        if MODE != "delete" or not (any(ours for _, _, ours in wiki_pages(newapp.wiki_key()))
                                    or plane_project(*newapp.plane()[:2])
                                    or (api(env, f"repos/{OWNER}/{NAME}", missing_ok=True) or {}).get("template_repository")):
            fail(f"{NAME} não está no apps.yaml: só dá para remover apps criados por ele")
        info(f"{NAME} já saiu do apps.yaml: terminando de remover o que sobrou")
        app = {}
    if MODE == "delete":
        if CONFIRM != NAME:
            fail("para apagar, digite o nome do app no campo de confirmação")
        data = [x for x, on in (("database", app.get("database")), ("bucket", app.get("bucket"))) if on]
        warn(f"DELETE vai destruir: {', '.join(data) or 'nenhum dado'}. O repositório é perguntado na aprovação")
        for path, _, ours in wiki_pages(newapp.wiki_key()):
            info(f"Página {path} da wiki: {'será apagada' if ours else 'mantida (não foi criada pelo create-app)'}")
        base, key, _ = newapp.plane()
        project = plane_project(base, key)
        if project:
            cards = http(f"{base}/projects/{project['id']}/issues/?per_page=100", key).get("total_count", "?")
            warn(f"Projeto '{project['name']}' do Plane: será APAGADO com {cards} card(s)")
    else:
        info("DISABLE tira o app do cluster e mantém os dados")
    done("Verificações concluídas")


def disable_pr():
    step("Pull request de desativação", f"Abre o PR que tira {NAME} do cluster. Os dados não são tocados.")
    env = github()
    app = listed(env)
    if app is None:
        skip(f"{NAME} não está mais no apps.yaml: nada para desativar")
        return out(pull_request="")
    with tempfile.TemporaryDirectory() as tmp:
        url = branch_with(env, tmp, f"app/{NAME}-disable", ["disable", NAME], f"🔧 chore: disable the {NAME} app",
                          lambda work, changes: disable_body(app, changes))
    if url:
        done(f"Pull request pronto para revisão: {url}")
    else:
        skip("O app já está desativado na main")
    out(pull_request=url)


def startpage_unlink():
    def remove(links):
        kept = [link for link in links if link["id"] != NAME]
        return kept if len(kept) < len(links) else None

    if newapp.startpage_links(remove):
        done(f"Startpage: link de {NAME} removido")
    else:
        skip("Startpage: nenhum link para remover")


def disable():
    step("Retirada do cluster", "Junta o PR aprovado, espera o Argo CD remover o app e tira o link da Startpage.")
    env = github()
    merge(env, os.environ.get("REMOVE_PR", ""))
    info(f"Esperando o deployment de {NAME} sumir do cluster (limite de 15 minutos)")
    for attempt in range(60):   # Argo CD polls main every 3 minutes
        r = run(["kubectl", "get", "deployment", "-n", NAME, "-o", "name"], check=False)
        if r.returncode == 0 and not r.stdout.strip():
            done(f"{NAME} saiu do cluster")
            startpage_unlink()
            return
        newapp.waiting(attempt, f"Esperando o Argo CD remover o app {NAME} do cluster", newapp.argocd("root"))
        time.sleep(15)
    fail(f"{NAME} ainda está rodando depois de 15 minutos; veja o app root no Argo CD")


def purge():
    step("Destruição dos dados", "Só no modo delete: faz o dump final e apaga banco, bucket, chave e item do 1Password.")
    if MODE != "delete":
        skip("Modo disable: os dados são mantidos")
        return out(pull_request="")
    env = github()
    app = listed(env)
    if app is None:
        skip(f"{NAME} não está mais no apps.yaml: os dados já foram removidos")
        return out(pull_request="")
    final = pathlib.Path.cwd() / "purged"   # kept as an output file of the execution
    with tempfile.TemporaryDirectory() as tmp:
        url = branch_with(env, tmp, f"app/{NAME}-purge", ["purge", NAME, "--confirm", CONFIRM],
                          f"🔥 chore: purge the {NAME} app",
                          lambda work, changes: purge_body(app, changes),
                          {"GARAGE_ADMIN_TOKEN": secret("Garage admin token"), "APP_PURGE_DIR": str(final)})
    merge(env, url)
    done(f"Dados de {NAME} destruídos")
    out(pull_request=url)


def unsubscribe_feed():
    api_ = newapp.freshrss()
    if not api_:
        return
    call, subscriptions = api_
    for feed in subscriptions():
        if feed["url"] == newapp.feed_url():
            call("/subscription/edit", {"ac": "unsubscribe", "s": feed["id"], "T": call("/token").strip()})
            done("FreshRSS: feed de releases removido")


def unregister():
    """The opposite of create-app's register: Plane project and wiki pages."""
    step("Limpeza dos registros", "Apaga (delete) ou marca como desativado (disable) o que o create-app criou.")
    info("Tratando as páginas do app na Wiki.js")
    today = datetime.date.today().isoformat()
    auth = newapp.wiki_key()
    pages = wiki_pages(auth)
    if MODE == "delete" and pages:
        site = http(f"{WIKI}/_api/sites/current", auth)["id"]
    for path, page, ours in pages:
        if not ours:
            skip(f"Wiki: {path} mantida (não foi criada pelo create-app)")
        elif MODE == "delete":
            http(f"{WIKI}/_api/sites/{site}/pages/{page['id']}", auth, method="DELETE")
            done(f"Wiki: {path} apagada")
        else:
            mark = f"Página {MARK.format('a')}."
            result = newapp.wiki_tool(auth, "update_page", {
                "path": path, "baseVersionId": page["versionId"], "reason": "App desativado pelo flow remove-app.",
                "edits": [{"oldText": mark, "newText": f"{mark}\n> **App desativado em {today}.**"}]})
            if result.get("isError"):
                warn(f"Wiki: {path} não foi marcada: {result['content'][0]['text'][:200]}")
            else:
                done(f"Wiki: {path} marcada como desativada")

    if MODE == "delete":
        info("Removendo o feed de releases do FreshRSS")
        unsubscribe_feed()
    info("Tratando o projeto do app no Plane")
    base, key, item = newapp.plane()
    project = plane_project(base, key)
    if not project:
        skip("Plane: nenhum projeto criado pelo create-app")
    elif MODE == "delete":
        http(f"{base}/projects/{project['id']}/", key, method="DELETE")
        done(f"Plane: projeto '{project['name']}' apagado")
    else:
        http(f"{base}/projects/{project['id']}/archive/", key, method="POST")
        done(f"Plane: projeto '{project['name']}' arquivado")
    if MODE == "delete":   # the card stays as history, cancelled
        homelab = next(p for p in http(f"{base}/projects/", key)["results"] if p["identifier"] == item("board"))["id"]
        issues = http(f"{base}/projects/{homelab}/issues/?per_page=100&order_by=-created_at", key)["results"]
        states = http(f"{base}/projects/{homelab}/states/", key)["results"]
        for issue in issues:
            if issue["name"] == f"Novo app: {NAME}":
                http(f"{base}/projects/{homelab}/issues/{issue['id']}/", key,
                     {"state": next(s["id"] for s in states if s["group"] == "cancelled")}, method="PATCH")
                done("Plane: card 'Novo app' movido para cancelado")


def repository():
    step("Repositório no GitHub", "Só apaga se o modo for delete e você tiver marcado essa opção no Resume.")
    if MODE != "delete" or not DELETE_REPOSITORY:
        skip("Repositório mantido")
        return
    env = github()
    full = f"{OWNER}/{NAME}"
    repo = api(env, f"repos/{full}", missing_ok=True)
    if repo is None:
        skip(f"{full} não existe")
        return
    # only a repository that was generated from a template, never a template itself
    if repo.get("is_template") or not repo.get("template_repository"):
        fail(f"{full} não foi criado de um template: se quiser mesmo, apague à mão")
    info(f"Apagando o repositório {full}")
    api(env, f"repos/{full}", "DELETE")
    done(f"Repositório {full} apagado (a imagem no ghcr.io fica: apague o pacote à mão)")


if __name__ == "__main__":
    phases = {f.__name__: f for f in (check, disable_pr, disable, purge, unregister, repository)}
    if len(sys.argv) != 2 or sys.argv[1] not in phases:
        fail(f"usage: removeapp.py {'|'.join(phases)}")
    phases[sys.argv[1]]()
