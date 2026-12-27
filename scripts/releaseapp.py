#!/usr/bin/env python3
"""Phases of the "release app" Kestra flow (k8s/kestra/flows/release-app.yaml).

check -> tag -> pull_request -> [approval, only when there is something to merge] -> deploy
`tag` creates vX.Y.Z in the app repository (GitHub Actions builds the image). The first release also publishes the
app on the cluster; later ones normally arrive by themselves through the deploy job of the app repository.
"""
import os, pathlib, re, sys, tempfile, time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import newapp
from newapp import OWNER, REPO, api, clone, fail, github, out, run, secret, waiting
from removeapp import branch_with, entry, merge

NAME = os.environ.get("RELEASE_NAME", "")
VERSION = os.environ.get("RELEASE_VERSION", "")
newapp.NAME, newapp.VERSION = NAME, VERSION
import removeapp
removeapp.NAME = NAME


def check():
    if not re.fullmatch(r"\d+\.\d+\.\d+", VERSION):
        fail("version: X.Y.Z")
    env = github()
    with tempfile.TemporaryDirectory() as tmp:
        app = entry(clone(env, REPO, pathlib.Path(tmp) / "homelab"))
    if app is None:
        fail(f"{NAME} is not in apps.yaml")
    if app.get("disabled"):
        fail(f"{NAME} is disabled")
    if api(env, f"repos/{OWNER}/{NAME}", missing_ok=True) is None:
        fail(f"the repository {OWNER}/{NAME} does not exist")
    print(f"release {VERSION} of {NAME}" + (" (first publication)" if app.get("published") is False else ""))


def tag():
    newapp.release()


def pull_request():
    env = github()
    with tempfile.TemporaryDirectory() as tmp:
        url = branch_with(env, tmp, f"app/{NAME}-v{VERSION}", ["publish", NAME, "--version", VERSION],
                          f"🚀 chore({NAME}): publish {VERSION}",
                          f"Publishes {NAME} {VERSION} on the cluster. Opened by the Kestra flow release-app.")
    print(f"pull request: {url}" if url else f"the homelab already points at {VERSION}: nothing to merge")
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
        return links + [{"id": NAME, "group": "Cluster", "name": (app.get("title") or NAME)[:60], "url": url,
                         "desc": (app.get("description") or "")[:120], "source": "", "monitor": True,
                         "icon": favicon(host)}]

    if newapp.startpage_links(add):
        print(f"startpage: link to {url} added")


def deploy():
    env = github()
    merge(env, os.environ.get("RELEASE_PR", ""))
    full = f"{OWNER}/{NAME}"
    # With the deploy token, later release tags deploy by themselves. Without it the deploy job would fail the release,
    # so it stays off and this flow publishes each version.
    token = secret("GitHub - Homelab Deploy Token", optional=True)
    if token:
        run(["gh", "secret", "set", "HOMELAB_DEPLOY_TOKEN", "--repo", full], stdin=token, env=env)
        if api(env, f"repos/{full}/actions/variables/HOMELAB_DEPLOY", missing_ok=True) is None:
            api(env, f"repos/{full}/actions/variables", "POST", {"name": "HOMELAB_DEPLOY", "value": "true"})
    else:
        print("note: no deploy token in the Kestra vault, release each version with this flow")
    host = f"{NAME}.{newapp.DOMAIN}"
    for attempt in range(80):
        image = run(["kubectl", "get", "deployment", "-n", NAME, "-o", "jsonpath={..image}"], check=False).stdout
        # availability only, no credentials sent: the internal CA is not in the image
        code = run(["curl", "-sk", "-m", "10", "-o", "/dev/null", "-w", "%{http_code}", f"https://{host}/healthz"], check=False).stdout
        if image.endswith(f":{VERSION}") and code == "200":
            print(f"https://{host} is up with {VERSION}")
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
    fail(f"https://{host} is not serving {VERSION} after 20 minutes; check the app in Argo CD")


if __name__ == "__main__":
    phases = {f.__name__: f for f in (check, tag, pull_request, deploy)}
    if len(sys.argv) != 2 or sys.argv[1] not in phases:
        fail(f"usage: releaseapp.py {'|'.join(phases)}")
    phases[sys.argv[1]]()
