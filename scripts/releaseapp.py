#!/usr/bin/env python3
"""Phases of the "release app" Kestra flow (k8s/kestra/flows/release-app.yaml).

check -> tag -> pull_request -> [approval, only when there is something to merge] -> deploy
`tag` creates vX.Y.Z in the app repository (GitHub Actions builds the image). The first release also publishes the
app on the cluster; later ones normally arrive by themselves through the deploy job of the app repository.
"""
import os, pathlib, re, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import newapp
from newapp import OWNER, REPO, api, clone, done, fail, github, info, out, run, secret, skip, step, waiting, warn
from removeapp import branch_with, entry, merge

NAME = os.environ.get("RELEASE_NAME", "")
VERSION = os.environ.get("RELEASE_VERSION", "")
newapp.NAME, newapp.VERSION = NAME, VERSION
import removeapp
removeapp.NAME = NAME


def check():
    step("Verificações antes do release",
         f"Confere a versão {VERSION}, o app {NAME} no apps.yaml e o repositório. Nada é alterado nesta etapa.")
    if not re.fullmatch(r"\d+\.\d+\.\d+", VERSION):
        fail("version: X.Y.Z")
    env = github()
    info(f"Procurando {NAME} no apps.yaml da main")
    with tempfile.TemporaryDirectory() as tmp:
        app = entry(clone(env, REPO, pathlib.Path(tmp) / "homelab"))
    if app is None:
        fail(f"{NAME} não está no apps.yaml")
    if app.get("disabled"):
        fail(f"{NAME} está desativado")
    info(f"Conferindo se o repositório {OWNER}/{NAME} existe")
    if api(env, f"repos/{OWNER}/{NAME}", missing_ok=True) is None:
        fail(f"o repositório {OWNER}/{NAME} não existe")
    done(f"Pronto para o release {VERSION} de {NAME}" + (" (primeira publicação)" if app.get("published") is False else ""))


def tag():
    newapp.release()


def publish_body(app, changes):
    """Description of the pull request that publishes VERSION."""
    first = app.get("published") is False
    repository = f"https://github.com/{OWNER}/{NAME}"
    return newapp.pr_markdown(
        "release-app", f"🚀 Publicar {app.get('title') or NAME} {VERSION}", quote=app.get("description", ""),
        rows=[("App", f"`{NAME}`"),
              ("Versão", f"[`v{VERSION}`]({repository}/tree/v{VERSION})" + (" (primeira publicação)" if first else "")),
              ("Imagem", f"`ghcr.io/{OWNER}/{NAME}:{VERSION}`"),
              ("Repositório", newapp.repository_link(app.get("private"))),
              ("Endereço", f"`https://{NAME}.{newapp.DOMAIN}`")],
        changes=changes,
        alert=("IMPORTANT", f"**O merge publica no cluster:** o Argo CD lê a `main` e sobe a versão {VERSION}."),
        checks=["A versão é a que você quer publicar", "O GitHub Actions do app terminou com sucesso (o flow já conferiu a imagem)"],
        steps=["**Aprovar:** clicar em **Resume** na execução do `release-app`, no Kestra. O flow junta este PR.",
               f"O flow espera o Argo CD e confere `https://{NAME}.{newapp.DOMAIN}/healthz`.",
               "No primeiro release, o app entra na Startpage (quando tem front-end)."])


def pull_request():
    step("Pull request de publicação", f"Aponta o homelab para a versão {VERSION}. Só abre PR se algo mudar.")
    env = github()
    published = removeapp.listed(env)
    info(f"Atualizando o chart de {NAME} no branch app/{NAME}-v{VERSION}")
    with tempfile.TemporaryDirectory() as tmp:
        url = branch_with(env, tmp, f"app/{NAME}-v{VERSION}", ["publish", NAME, "--version", VERSION],
                          f"🚀 chore({NAME}): publish {VERSION}",
                          # the branch already has the app marked as published: main tells whether this is the first
                          lambda work, changes: publish_body(published or {}, changes))
    if url:
        done(f"Pull request pronto para revisão: {url}")
    else:
        skip(f"O homelab já está na versão {VERSION}: nada para juntar (sem pausa de revisão)")
    out(pull_request=url)


def favicon(host):
    """Address of the app's own icon, or "" (the Startpage then draws the initial)."""
    for path in ("favicon.svg", "favicon.ico"):
        url = f"https://{host}/{path}"
        code, _, kind = run(["curl", "-sk", "-m", "10", "-o", "/dev/null", "-w", "%{http_code} %{content_type}", url],
                            check=False).stdout.partition(" ")
        # a single page app answers 200 with HTML to any path; 64 is the Startpage's limit
        if code == "200" and kind.startswith("image/") and len(url) <= 64:
            return url
    return ""


def startpage_link(env, host):
    """Puts the published app on the Startpage; a link already there is left as the user edited it."""
    url = f"https://{host}"

    def add(links):
        if any(link["id"] == NAME or link["url"].rstrip("/") == url for link in links):
            return None
        with tempfile.TemporaryDirectory() as tmp:
            app = entry(clone(env, REPO, pathlib.Path(tmp) / "homelab")) or {}
        if app.get("frontend") is False:   # only an API: nothing to open in a browser
            return None
        return links + [{"id": NAME, "group": "Cluster", "name": (app.get("title") or NAME)[:60], "url": url,
                         "desc": (app.get("description") or "")[:120], "source": "", "monitor": True,
                         "icon": favicon(host)}]

    if newapp.startpage_links(add):
        done(f"Startpage: link para {url} adicionado")
    else:
        skip("Startpage: nenhum link novo para adicionar")


def deploy():
    step("Publicação no cluster",
         f"Junta o PR (se houver), espera o Argo CD aplicar a versão {VERSION} e confere se o app responde.")
    env = github()
    merge(env, os.environ.get("RELEASE_PR", ""))
    full = f"{OWNER}/{NAME}"
    # With the deploy token, later release tags deploy by themselves. Without it the deploy job would fail the release,
    # so it stays off and this flow publishes each version.
    token = secret("GitHub - Homelab Deploy Token", optional=True)
    if token:
        info("Ligando o deploy automático dos próximos releases no repositório do app")
        run(["gh", "secret", "set", "HOMELAB_DEPLOY_TOKEN", "--repo", full], stdin=token, env=env)
        if api(env, f"repos/{full}/actions/variables/HOMELAB_DEPLOY", missing_ok=True) is None:
            api(env, f"repos/{full}/actions/variables", "POST", {"name": "HOMELAB_DEPLOY", "value": "true"})
    else:
        warn("Sem token de deploy no cofre do Kestra: publique cada versão por este flow")
    host = f"{NAME}.{newapp.DOMAIN}"
    info(f"Esperando a imagem {VERSION} no cluster e https://{host}/healthz responder 200 (limite de 20 minutos)")
    for attempt in range(80):
        image = run(["kubectl", "get", "deployment", "-n", NAME, "-o", "jsonpath={..image}"], check=False).stdout
        # availability only, no credentials sent: the internal CA is not in the image
        code = run(["curl", "-sk", "-m", "10", "-o", "/dev/null", "-w", "%{http_code}", f"https://{host}/healthz"], check=False).stdout
        if image.endswith(f":{VERSION}") and code == "200":
            done(f"https://{host} no ar com a versão {VERSION}")
            info("Conferindo o link do app na Startpage")
            startpage_link(env, host)
            return out(url=f"https://{host}")
        if not image:   # first publication: Argo CD only reads main every 3 minutes
            waiting(attempt, f"Esperando o Argo CD criar o app {NAME} no cluster (ele lê a main a cada 3 minutos)",
                    newapp.argocd("root"))
        elif not image.endswith(f":{VERSION}"):
            waiting(attempt, f"Esperando o Argo CD trocar a imagem de {NAME} para {VERSION}", newapp.argocd(NAME))
        else:
            waiting(attempt, f"Versão {VERSION} no cluster; esperando https://{host} responder", newapp.argocd(NAME))
        time.sleep(15)
    fail(f"https://{host} não está servindo a versão {VERSION} depois de 20 minutos; veja o app no Argo CD")


if __name__ == "__main__":
    phases = {f.__name__: f for f in (check, tag, pull_request, deploy)}
    if len(sys.argv) != 2 or sys.argv[1] not in phases:
        fail(f"usage: releaseapp.py {'|'.join(phases)}")
    phases[sys.argv[1]]()
