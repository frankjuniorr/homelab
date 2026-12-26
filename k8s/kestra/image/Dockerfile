# Kestra LTS (slim) plus what the homelab flows call: kubectl, kubeseal, psql, restic and the 1Password CLI.
FROM kestra/kestra:v2.0.17-slim

USER root
RUN set -eu \
 && apt-get update && apt-get install -y --no-install-recommends ca-certificates curl bzip2 unzip git python3 python3-yaml \
 # the client must not be older than the server (postgres_image_version): pg_dump refuses a newer one
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSLo /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
 && . /etc/os-release \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $VERSION_CODENAME-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update && apt-get install -y --no-install-recommends postgresql-client-18 \
 && cd /tmp \
 && curl -fsSLO https://dl.k8s.io/release/v1.37.4/bin/linux/amd64/kubectl \
 && echo "$(curl -fsSL https://dl.k8s.io/release/v1.37.4/bin/linux/amd64/kubectl.sha256)  kubectl" | sha256sum -c \
 && install -m 0755 kubectl /usr/local/bin/kubectl \
 && curl -fsSLo kubeseal.tar.gz https://github.com/bitnami-labs/sealed-secrets/releases/download/v0.41.2/kubeseal-0.41.2-linux-amd64.tar.gz \
 && echo "666b5db6788ad1dedb56e2d97064e1cc3779aa77bbd6f4b56b62beeb1941ed79  kubeseal.tar.gz" | sha256sum -c \
 && tar -xzf kubeseal.tar.gz -C /usr/local/bin kubeseal \
 && curl -fsSLo gh.tar.gz https://github.com/cli/cli/releases/download/v2.108.0/gh_2.108.0_linux_amd64.tar.gz \
 && echo "09e70fd99387e52be0194131aafbac111d3404970ccc0a936f77654bba5f691e  gh.tar.gz" | sha256sum -c \
 && tar -xzf gh.tar.gz && install -m 0755 gh_2.108.0_linux_amd64/bin/gh /usr/local/bin/gh \
 && curl -fsSLo restic.bz2 https://github.com/restic/restic/releases/download/v0.20.0/restic_0.20.0_linux_amd64.bz2 \
 && echo "0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7  restic.bz2" | sha256sum -c \
 && bunzip2 restic.bz2 && install -m 0755 restic /usr/local/bin/restic \
 && curl -fsSLo op.zip https://cache.agilebits.com/dist/1P/op2/pkg/v2.44.0/op_linux_amd64_v2.44.0.zip \
 && echo "1a4ee124f17d306bb280916be7cb51b0ff897944f776f2110d2d19b05b54824c  op.zip" | sha256sum -c \
 && unzip -q op.zip op -d /usr/local/bin \
 && apt-get purge -y unzip && apt-get clean && rm -rf /var/lib/apt/lists/* /tmp/*
RUN /app/kestra plugins install io.kestra.plugin:plugin-script-shell:2.1.0
ENV KUBESEAL_BIN=/usr/local/bin/kubeseal HOME=/home/kestra
USER kestra
