#!/usr/bin/env python3
"""Creates, disables and purges the apps listed in apps.yaml. Idempotent: `new` twice changes nothing.

Credentials live in 1Password (vault "Homelab | Kestra", one item per app), never in the repository or the
Ansible vault, so the same script can run inside Kestra. PostgreSQL (role `provisioner`) and Garage (admin API)
only accept the cluster nodes, so their commands run through the Kestra pod unless APP_IN_CLUSTER is set.
"""
import argparse, base64, datetime, hashlib, json, os, pathlib, re, secrets, shutil, subprocess, sys
import urllib.parse
import yaml

ROOT = pathlib.Path(os.environ.get("APP_ROOT") or pathlib.Path(__file__).resolve().parent.parent)
LIST = ROOT / "apps.yaml"
VAULT = os.environ.get("APP_OP_VAULT", "Homelab | Kestra")
DOMAIN = os.environ.get("HOMELAB_DOMAIN", "frank.lab.io")
HOST = f"netuno-host.{DOMAIN}"
CERT = "/api/v1/namespaces/kube-system/services/http:sealed-secrets-controller:http/proxy/v1/cert.pem"
OWNER = "frankjuniorr"
PULL_ITEM = "GitHub - GHCR pull"
PULL_SECRET = "ghcr-pull"
NAME = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
RESERVED = {"acervo", "postgres", "provisioner", "kestra", "wikijs", "atuin", "calm", "startpage", "garage", "garage-console",
            "homepage", "argocd", "gateway", "external", "assets", "s3", "default"}


def run(argv, stdin=None, check=True):
    r = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=600)
    if check and r.returncode:
        # PostgreSQL echoes the failing statement, which may carry a new role password
        message = re.sub(r"(PASSWORD\s+')[^'\n]*", r"\1***", r.stderr.strip())
        sys.exit(f"{argv[0]} falhou: {message[:600]}")
    return r


def kubectl(*args):
    base = ["kubectl"]
    if not os.environ.get("APP_IN_CLUSTER"):
        base += ["--kubeconfig", os.path.expanduser("~/.kube/homelab.yaml")]
    return base + list(args)


def inside(argv):
    """argv run from a cluster node (the only sources PostgreSQL and the Garage admin API accept)."""
    return argv if os.environ.get("APP_IN_CLUSTER") else kubectl("exec", "-i", "-n", "kestra", "deploy/kestra", "--", *argv)


# --- apps.yaml ---------------------------------------------------------------------------------------------------
def load():
    data = yaml.safe_load(LIST.read_text()) if LIST.exists() else None
    return (data or {}).get("apps") or {}


def save(apps):
    head = "".join(l for l in LIST.read_text().splitlines(True) if l.startswith("#")) if LIST.exists() else ""
    LIST.write_text(head + yaml.safe_dump({"apps": apps}, sort_keys=False, allow_unicode=True))


# --- 1Password ---------------------------------------------------------------------------------------------------
def op_item(name):
    r = run(["op", "item", "get", f"app {name}", "--vault", VAULT, "--format", "json", "--reveal"], check=False)
    if r.returncode:
        if "isn't an item" in r.stderr:
            return None
        sys.exit(f"o comando op falhou: {r.stderr.strip()[:300]}")
    return {f["label"]: f.get("value", "") for f in json.loads(r.stdout)["fields"]}


def external_secret(variable, source):
    """A field of another 1Password item, for what no script can generate (tokens of other services)."""
    r = run(["op", "item", "get", source["item"], "--vault", VAULT, "--format", "json", "--reveal"], check=False)
    if r.returncode:
        sys.exit(f"{variable}: não consegui ler o item \"{source['item']}\" do cofre {VAULT}: {r.stderr.strip()[:300]}")
    value = next((f.get("value", "") for f in json.loads(r.stdout)["fields"] if f.get("label") == source["field"]), "")
    if not value:
        sys.exit(f"{variable}: o item \"{source['item']}\" não tem o campo \"{source['field']}\"")
    return value


def op_save(name, fields, exists):
    item = {"title": f"app {name}", "category": "SECURE_NOTE",
            "fields": [{"id": k, "label": k, "type": "CONCEALED", "value": v} for k, v in fields.items()]}
    if exists:
        current = json.loads(run(["op", "item", "get", f"app {name}", "--vault", VAULT, "--format", "json", "--reveal"]).stdout)
        current["fields"] = [f for f in current["fields"] if f.get("label") not in fields] + item["fields"]
        run(["op", "item", "edit", current["id"], "--vault", VAULT], stdin=json.dumps(current))
    else:
        run(["op", "item", "create", "--vault", VAULT, "-"], stdin=json.dumps(item))


# --- PostgreSQL --------------------------------------------------------------------------------------------------
def provisioner_password():
    return run(["op", "item", "get", "PostgreSQL provisioner", "--vault", VAULT, "--fields", "password", "--reveal"]).stdout.strip()


def psql(sql, db="postgres"):
    # The password travels on the first line of stdin, never on a command line.
    cmd = f'IFS= read -r PGPASSWORD; export PGPASSWORD; exec psql -X -q -At -v ON_ERROR_STOP=1 -h {HOST} -U provisioner -d {db}'
    return run(inside(["sh", "-c", cmd]), stdin=provisioner_password() + "\n" + sql).stdout.strip()


def database_exists(name):
    return psql(f"SELECT 1 FROM pg_database WHERE datname = '{name}';") == "1"


def ensure_database(name, password):
    # name is validated and password is hex, so both are safe inside quotes.
    if psql(f"SELECT 1 FROM pg_roles WHERE rolname = '{name}';") != "1":
        psql(f"CREATE ROLE \"{name}\" LOGIN PASSWORD '{password}';")
        print(f"✅ PostgreSQL: usuário {name} criado")
    if not database_exists(name):
        psql(f'CREATE DATABASE "{name}" OWNER "{name}";\nSET ROLE "{name}";\n'
             f'REVOKE CONNECT, TEMPORARY ON DATABASE "{name}" FROM PUBLIC;')
        print(f"✅ PostgreSQL: banco {name} criado")


# --- Garage ------------------------------------------------------------------------------------------------------
def garage_token():
    if os.environ.get("GARAGE_ADMIN_TOKEN"):
        return os.environ["GARAGE_ADMIN_TOKEN"]
    out = run(["ansible-vault", "view", str(ROOT / "stacks/group_vars/all/vault.yml"), "--vault-password-file",
               os.path.expanduser("~/.config/homelab-iac/.vault_pass")]).stdout
    return yaml.safe_load(out)["vault_garage_admin_token"]


def garage(path, body=None, missing_ok=False):
    config = f'header = "Authorization: Bearer {garage_token()}"\n'
    if body is not None:
        config += f'request = "POST"\nheader = "Content-Type: application/json"\ndata = {json.dumps(json.dumps(body))}\n'
    r = run(inside(["curl", "-sS", "-w", "\n%{http_code}", "-K", "-", f"http://{HOST}:3903{path}"]), stdin=config)
    text, code = r.stdout.rsplit("\n", 1)
    if code == "404" and missing_ok:
        return None
    if not code.startswith("2"):
        sys.exit(f"garage {path.split('?')[0]}: HTTP {code} {text[:300]}")
    return json.loads(text) if text.strip() else {}


def ensure_bucket(name, item):
    bucket = garage(f"/v2/GetBucketInfo?globalAlias={name}", missing_ok=True)
    if bucket is None:
        bucket = garage("/v2/CreateBucket", {"globalAlias": name})
        print(f"✅ Garage: bucket {name} criado")
    fields = {}
    if not item.get("s3_access_key"):
        key = garage("/v2/CreateKey", {"name": f"app-{name}"})
        fields = {"s3_access_key": key["accessKeyId"], "s3_secret_key": key["secretAccessKey"]}
        print(f"✅ Garage: chave app-{name} criada")
    key_id = fields.get("s3_access_key") or item["s3_access_key"]
    if not any(k["accessKeyId"] == key_id and k["permissions"].get("write") for k in bucket.get("keys", [])):
        garage("/v2/AllowBucketKey", {"bucketId": bucket["id"], "accessKeyId": key_id,
                                      "permissions": {"read": True, "write": True, "owner": False}})
    return fields


# --- repository files --------------------------------------------------------------------------------------------
def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text() != text:
        path.write_text(text)
        print(f"📝 Arquivo gravado: {path.relative_to(ROOT)}")


def seal(name, data, secret=None, kind="Opaque", filename="secret.sealed.yaml"):
    sealed = ROOT / f"k8s/{name}/templates/{filename}"
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    if sealed.exists() and f"# input: {digest}\n" in sealed.read_text():   # secrets-ok: a digest of random secrets
        return digest
    cert = run(kubectl("get", "--raw", CERT)).stdout
    manifest = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": secret or f"{name}-env", "namespace": name},
                "type": kind, "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()}}
    tmp = pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / f"sealing-cert-{os.getpid()}.pem"
    tmp.write_text(cert)
    try:
        binary = os.environ.get("KUBESEAL_BIN") or shutil.which("kubeseal")
        if binary:
            argv = [binary]
        else:
            image = re.search(r'^kubeseal_image:\s*"?([^"\s#]+)', (ROOT / "stacks/group_vars/all/stacks.yml").read_text(), re.M)[1]
            argv = ["docker", "run", "--rm", "-i", "--network", "none", "-v", f"{tmp}:{tmp}:ro", image]
        out = run(argv + ["--cert", str(tmp), "--format", "yaml"], stdin=json.dumps(manifest)).stdout
    finally:
        tmp.unlink()
    write(sealed, f"# Sealed by scripts/app.py.\n# input: {digest}\n{out}")
    return digest


def seal_pull_secret(name):
    """Token that lets the cluster pull the private image (classic token, read:packages only)."""
    token = os.environ.get("GHCR_PULL_TOKEN") or run(   # secrets-ok: read from the environment or 1Password
        ["op", "item", "get", PULL_ITEM, "--vault", VAULT, "--fields", "credential", "--reveal"]).stdout.strip()
    auth = base64.b64encode(f"{OWNER}:{token}".encode()).decode()
    seal(name, {".dockerconfigjson": json.dumps({"auths": {"ghcr.io": {"auth": auth}}})},
         secret=PULL_SECRET, kind="kubernetes.io/dockerconfigjson", filename="pull.sealed.yaml")


def files(name, app, secret_digest, version=None):
    chart = ROOT / f"k8s/{name}"
    values = chart / "values.yaml"
    tag = version or (yaml.safe_load(values.read_text())["image"]["tag"] if values.exists() else app.get("version", "0.1.0"))
    write(chart / "Chart.yaml", f"# Generated by scripts/app.py from apps.yaml.\napiVersion: v2\nname: {name}\n"
          f"version: 0.1.0\ndependencies:\n  - name: app\n    version: 0.1.0\n    repository: file://../charts/app\n")
    write(chart / "templates/app.yaml", '{{ include "app.all" . }}\n')
    # part of the app, so disabling it (Argo CD finalizer) takes the namespace away too
    write(chart / "templates/namespace.yaml", f"apiVersion: v1\nkind: Namespace\nmetadata:\n  name: {name}\n")
    doc = {"image": {"repository": app["image"], "tag": str(tag)}, "hostname": f"{name}.{DOMAIN}",
           "resources": app["resources"]}
    if app.get("frontend", True):   # an app without pages has no card in the Homepage
        doc["homepage"] = {"name": app.get("title", name), "description": app.get("description", ""),
                           "icon": app.get("icon", "mdi-application")}
    for key in ("port", "healthPath", "env"):
        if key in app:
            doc[key] = app[key]
    if app.get("serviceAccount"):
        doc["serviceAccount"] = True
    if app.get("private"):
        doc["pullSecretName"] = PULL_SECRET
    if secret_digest:
        doc["secretName"] = f"{name}-env"
        doc["podAnnotations"] = {"checksum/env": secret_digest[:16]}
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    # the deploy job edits this line with a sed that expects the quotes
    text = re.sub(r"^  tag: .*$", f'  tag: "{tag}"', text, count=1, flags=re.M)
    write(values, "# Generated by scripts/app.py from apps.yaml; only image.tag is kept across runs.\n" + text)
    if app.get("published") is False:   # no release yet: everything is ready, but Argo CD does not deploy it
        (ROOT / f"k8s/apps/{name}.yaml").unlink(missing_ok=True)
        return
    write(ROOT / f"k8s/apps/{name}.yaml", f"""# Generated by scripts/app.py. The finalizer makes removing this file remove the app from the cluster.
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: {name}
  namespace: argocd
  finalizers:
    - resources-finalizer.argocd.argoproj.io
spec:
  project: default
  source:
    repoURL: https://github.com/frankjuniorr/homelab.git
    targetRevision: main
    path: k8s/{name}
  destination:
    server: https://kubernetes.default.svc
    namespace: {name}
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
    retry:
      limit: 10
      backoff:
        duration: 15s
        factor: 2
        maxDuration: 3m
    syncOptions:
      - CreateNamespace=true
""")


# --- commands ----------------------------------------------------------------------------------------------------
def new(args):
    name, apps = args.name, load()
    if not NAME.match(name) or (name not in apps and (name in RESERVED or (ROOT / f"k8s/{name}").exists())):
        sys.exit(f"nome inválido, reservado ou já usado: {name}")
    app = apps.get(name) or {
        "title": args.title or name, "description": args.description or "",
        "image": args.image or f"ghcr.io/frankjuniorr/{name}", "version": args.version,
        "database": args.database, "bucket": args.bucket,
        "resources": {"requests": {"cpu": "20m", "memory": "64Mi"}, "limits": {"cpu": "500m", "memory": "256Mi"}}}
    app.pop("disabled", None)
    if args.private:
        app["private"] = True
    if args.backend_only:
        app["frontend"] = False
    if args.unpublished and name not in load():
        app["published"] = False
    apps[name] = app
    save(apps)
    data = {}
    declared = app.get("secrets") or {}
    for variable, source in declared.items():
        if not ENV_NAME.match(variable) or not (source.get("generate") is True or {"item", "field"} <= set(source)):
            sys.exit(f"secrets.{variable}: use NOME_EM_MAIUSCULAS com {{generate: true}} ou {{item, field}}")
    generated = [v for v, source in declared.items() if source.get("generate")]
    if app.get("database") or app.get("bucket") or generated:
        print(f"🔹 Lendo as credenciais do app {name} no 1Password")
        item = op_item(name)
        exists, item = item is not None, item or {}
        fields = {}
        if app.get("database") and not item.get("db_password"):
            fields["db_password"] = secrets.token_hex(24)
        if app.get("bucket"):
            print(f"🔹 Garantindo o bucket {name} e a chave no Garage")
            fields.update(ensure_bucket(name, item))
        for variable in generated:   # kept in the app item, so reapplying does not change it
            if not item.get(variable):
                fields[variable] = secrets.token_hex(32)
        if fields:
            op_save(name, fields, exists)   # before the database: a password is never set and then lost
            item.update(fields)
        if app.get("database"):
            print(f"🔹 Garantindo o banco {name} no PostgreSQL")
            ensure_database(name, item["db_password"])
            data["DATABASE_URL"] = f"postgres://{name}:{item['db_password']}@{HOST}:5432/{name}?sslmode=disable"
        if app.get("bucket"):
            data.update(S3_ENDPOINT=f"http://{HOST}:3900", S3_REGION="garage", S3_BUCKET=name,
                        S3_ACCESS_KEY=item["s3_access_key"], S3_SECRET_KEY=item["s3_secret_key"])
        data.update({v: item[v] for v in generated})
    for variable, source in declared.items():
        if not source.get("generate"):
            print(f"🔹 Lendo {variable} do item \"{source['item']}\" no 1Password")
            data[variable] = external_secret(variable, source)
    if app.get("private"):
        print("🔹 Selando o token que permite ao cluster baixar a imagem privada")
        seal_pull_secret(name)
    print("🔹 Selando os secrets e gerando os arquivos do chart")
    files(name, app, seal(name, data) if data else None)
    if app.get("published") is False:
        print(f"✅ {name}: tudo preparado, ainda sem publicação (não há release). Publique com o flow release-app.")
    else:
        print(f"✅ {name}: pronto. Faça commit, abra o PR e junte; depois acesse https://{name}.{DOMAIN}")


def publish(args):
    apps = load()
    app = apps.get(args.name)
    if not app or app.get("disabled"):
        sys.exit(f"{args.name} não é um app ativo do apps.yaml")
    app.pop("published", None)
    save(apps)
    values = ROOT / f"k8s/{args.name}/values.yaml"
    digest = (yaml.safe_load(values.read_text()).get("podAnnotations") or {}).get("checksum/env")
    files(args.name, app, digest, args.version)


def disable(args):
    apps = load()
    if args.name not in apps:
        sys.exit(f"{args.name} não está no apps.yaml")
    apps[args.name]["disabled"] = True
    save(apps)
    (ROOT / f"k8s/apps/{args.name}.yaml").unlink(missing_ok=True)
    print(f"✅ {args.name}: sai do ar quando o PR for juntado (dados mantidos). `just app-new {args.name}` traz de volta.")


def s3(item, name, *args):
    config = f'user = "{item["s3_access_key"]}:{item["s3_secret_key"]}"\naws-sigv4 = "aws:amz:garage:s3"\n'
    r = run(inside(["curl", "-sS", "--fail", "-K", "-", *args]), stdin=config)
    return r.stdout


# --- final dumps of purged apps ----------------------------------------------------------------------------------
ARCHIVE = "purged-apps"
ARCHIVE_DAYS = 90
# README.txt stays for good: the nightly mirror never empties from an empty bucket, so expired dumps would stay there
LIFECYCLE = (f'<LifecycleConfiguration><Rule><ID>expire-dumps</ID><Status>Enabled</Status>'
             f'<Filter><Prefix>dumps/</Prefix></Filter><Expiration><Days>{ARCHIVE_DAYS}</Days></Expiration>'
             f'</Rule></LifecycleConfiguration>')


def s3_call(key, path, body=None, method="GET"):
    """Signed S3 request from a cluster node; the credentials and the body go through stdin, never argv."""
    script = ('umask 077; d=$(mktemp -d); IFS= read -r U; cat > "$d/body"; '
              'printf \'user = "%s"\\naws-sigv4 = "aws:amz:garage:s3"\\n\' "$U" > "$d/cfg"; '
              'if [ "$1" = PUT ]; then curl -sS --fail -K "$d/cfg" -X PUT --data-binary "@$d/body" '
              '-H "Content-Type: application/octet-stream" "$2"; else curl -sS --fail -K "$d/cfg" -X "$1" "$2"; fi; '
              'rc=$?; rm -rf "$d"; exit $rc')
    user = f'{key["accessKeyId"]}:{key["secretAccessKey"]}'
    return run(inside(["sh", "-c", script, "s3", method, f"http://{HOST}:3900/{path}"]),
               stdin=user + "\n" + (body or "")).stdout


def archive_dump(name, dump):
    """Keeps the final dump of a purged app in Garage; Garage deletes it after ARCHIVE_DAYS."""
    bucket = garage(f"/v2/GetBucketInfo?globalAlias={ARCHIVE}", missing_ok=True) \
        or garage("/v2/CreateBucket", {"globalAlias": ARCHIVE})
    key = garage("/v2/CreateKey", {"name": "app-purge"})   # lives only for this upload
    try:
        garage("/v2/AllowBucketKey", {"bucketId": bucket["id"], "accessKeyId": key["accessKeyId"],
                                      "permissions": {"read": True, "write": True, "owner": True}})
        s3_call(key, f"{ARCHIVE}?lifecycle", LIFECYCLE, "PUT")
        s3_call(key, f"{ARCHIVE}/README.txt", f"Final dumps of purged apps. dumps/ expires after {ARCHIVE_DAYS} days.\n", "PUT")
        path = f"dumps/{name}-{datetime.datetime.now():%Y%m%d-%H%M%S}.sql"
        s3_call(key, f"{ARCHIVE}/{path}", dump, "PUT")
        if s3_call(key, f"{ARCHIVE}/{path}") != dump:
            sys.exit("o dump arquivado não confere, nada foi apagado")
    finally:
        garage(f"/v2/DeleteKey?id={key['accessKeyId']}", {}, missing_ok=True)
    print(f"✅ Garage: dump final guardado em {ARCHIVE}/{path} por {ARCHIVE_DAYS} dias")


def empty_bucket(name, item):
    while True:
        xml = s3(item, name, f"http://{HOST}:3900/{name}?list-type=2")
        keys = [k.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")
                for k in re.findall(r"<Key>(.*?)</Key>", xml, re.S)]
        if not keys:
            return
        for key in keys:
            s3(item, name, "-X", "DELETE", f"http://{HOST}:3900/{name}/{urllib.parse.quote(key)}")
        print(f"🔹 Garage: {len(keys)} objeto(s) apagado(s)")


def purge(args):
    name, apps = args.name, load()
    if name not in apps:
        sys.exit(f"{name} não está no apps.yaml (só apps criados por este script podem ser apagados)")
    if not apps[name].get("disabled") and apps[name].get("published") is not False:
        sys.exit(f"desative {name} antes e junte o PR, para nada estar gravando nos dados")
    if run(kubectl("get", "namespace", name), check=False).returncode == 0 and \
            run(kubectl("get", "deployment", "-n", name, "-o", "name")).stdout.strip():
        sys.exit(f"{name} ainda está rodando: junte antes o PR de desativação")
    typed = args.confirm if args.confirm is not None else input(f"Digite o nome do app para destruir os dados ({name}): ")
    if typed != name:
        sys.exit("o nome não confere, nada foi apagado")
    app, item = apps[name], op_item(name) or {}
    if app.get("database") and database_exists(name):
        # Final dump as the app itself; kept outside the repository.
        folder = pathlib.Path(os.environ.get("APP_PURGE_DIR", "~/homelab-purged")).expanduser()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        out = folder / f"{name}-{datetime.date.today():%Y%m%d}.sql"
        print(f"🔹 Gerando o dump final do banco {name} antes de apagar")
        cmd = f"IFS= read -r PGPASSWORD; export PGPASSWORD; exec pg_dump -h {HOST} -U {name} -d {name}"
        dump = run(inside(["sh", "-c", cmd]), stdin=item["db_password"] + "\n").stdout
        out.touch(mode=0o600)
        out.write_text(dump)
        print(f"✅ PostgreSQL: dump final salvo em {out}")
        archive_dump(name, dump)
        psql(f'SET ROLE "{name}";\nDROP DATABASE "{name}" WITH (FORCE);')
        psql(f'DROP ROLE "{name}";')
        print("✅ PostgreSQL: banco e usuário apagados")
    if app.get("bucket"):
        print(f"🔹 Esvaziando e apagando o bucket {name}")
        bucket = garage(f"/v2/GetBucketInfo?globalAlias={name}", missing_ok=True)
        if bucket:
            empty_bucket(name, item)   # the nightly mirror on netuno keeps its copy
            garage(f"/v2/DeleteBucket?id={bucket['id']}", {})
        if item.get("s3_access_key"):
            garage(f"/v2/DeleteKey?id={item['s3_access_key']}", {}, missing_ok=True)
        print("✅ Garage: bucket e chave apagados")
    if item:
        run(["op", "item", "delete", f"app {name}", "--vault", VAULT, "--archive"])
    shutil.rmtree(ROOT / f"k8s/{name}", ignore_errors=True)
    (ROOT / f"k8s/apps/{name}.yaml").unlink(missing_ok=True)
    del apps[name]
    save(apps)
    if run(kubectl("get", "namespace", name), check=False).returncode == 0 and \
            run(kubectl("delete", "namespace", name, "--ignore-not-found"), check=False).returncode:   # CreateNamespace leaves it behind
        print(f"⚠️ Não consegui apagar o namespace {name}")
    print(f"✅ {name}: dados destruídos. Falta o commit da remoção.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(required=True)
    n = sub.add_parser("new"); n.set_defaults(func=new)
    n.add_argument("name"); n.add_argument("--title"); n.add_argument("--description")
    n.add_argument("--image"); n.add_argument("--version", default="0.1.0")
    n.add_argument("--database", action="store_true"); n.add_argument("--bucket", action="store_true")
    n.add_argument("--private", action="store_true", help="private image: seal the pull secret")
    n.add_argument("--backend-only", action="store_true", help="API without a front end: no Homepage card or Startpage link")
    n.add_argument("--unpublished", action="store_true", help="prepare everything but do not deploy yet")
    u = sub.add_parser("publish"); u.set_defaults(func=publish); u.add_argument("name"); u.add_argument("--version", required=True)
    d = sub.add_parser("disable"); d.set_defaults(func=disable); d.add_argument("name")
    g = sub.add_parser("purge"); g.set_defaults(func=purge); g.add_argument("name"); g.add_argument("--confirm")
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
