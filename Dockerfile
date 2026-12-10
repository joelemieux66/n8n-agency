FROM python:3.12-slim

WORKDIR /app

# xmlsec (SAML) builds against libxmlsec1 when no wheel matches the image.
RUN apt-get update && apt-get install -y --no-install-recommends libxmlsec1-dev libxml2-dev pkg-config build-essential \
    && rm -rf /var/lib/apt/lists/*

# Dependencies at the versions and hashes in uv.lock. scripts/lock-export.sh writes this file
# (extras: assistant, langgraph, s3, modules, youtube, slack).
COPY requirements-lock.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements-lock.txt

# SSH client for the tunnels to remote Docker hosts; curl and unzip for the tool downloads below.
# Placed after the pip layer so it never invalidates the expensive install cache.
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client curl ca-certificates unzip \
    && rm -rf /var/lib/apt/lists/*

# Kubernetes deploy target: helm, kubectl, and the aws CLI (EKS token exec plugin), pinned
# and checksum-verified. Build args so a bump is one line. TARGETARCH comes from the
# builder; unset, the image's own architecture is used.
ARG HELM_VERSION=3.16.4
ARG KUBECTL_VERSION=1.31.4
ARG AWSCLI_VERSION=2.22.35
ARG TARGETARCH
RUN set -eux; \
    ARCH="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$ARCH" in amd64|arm64) ;; *) echo "unsupported architecture: $ARCH (amd64 or arm64)" >&2; exit 1 ;; esac; \
    curl -fsSLo /tmp/helm.tgz "https://get.helm.sh/helm-v${HELM_VERSION}-linux-${ARCH}.tar.gz"; \
    curl -fsSL "https://get.helm.sh/helm-v${HELM_VERSION}-linux-${ARCH}.tar.gz.sha256sum" \
      | sed "s#helm-v${HELM_VERSION}-linux-${ARCH}.tar.gz#/tmp/helm.tgz#" | sha256sum -c -; \
    tar -xzf /tmp/helm.tgz -C /tmp; install -m 0755 "/tmp/linux-${ARCH}/helm" /usr/local/bin/helm; \
    curl -fsSLo /tmp/kubectl "https://dl.k8s.io/release/v${KUBECTL_VERSION}/bin/linux/${ARCH}/kubectl"; \
    echo "$(curl -fsSL "https://dl.k8s.io/release/v${KUBECTL_VERSION}/bin/linux/${ARCH}/kubectl.sha256")  /tmp/kubectl" \
      | sha256sum -c -; \
    install -m 0755 /tmp/kubectl /usr/local/bin/kubectl; \
    AWSARCH=$([ "$ARCH" = arm64 ] && echo aarch64 || echo x86_64); \
    curl -fsSLo /tmp/awscli.zip "https://awscli.amazonaws.com/awscli-exe-linux-${AWSARCH}-${AWSCLI_VERSION}.zip"; \
    unzip -q /tmp/awscli.zip -d /tmp; /tmp/aws/install --bin-dir /usr/local/bin --install-dir /usr/local/aws-cli; \
    rm -rf /tmp/helm.tgz /tmp/linux-${ARCH} /tmp/kubectl /tmp/awscli.zip /tmp/aws; \
    helm version --short; kubectl version --client; aws --version

# Copy application
# pyproject.toml is read at runtime for the app version and the module contract version.
COPY pyproject.toml .
COPY backend/ backend/
COPY frontend/ frontend/
COPY scripts/ scripts/
# agd_module_worker/ is launched by absolute path for out-of-process modules.
COPY agd_module_worker/ agd_module_worker/
# Bundled first-party modules, installed from Settings > Modules or AGD_BUNDLED_AUTO_INSTALL.
COPY modules/ modules/
# Workstation forwarder scripts, served by GET /api/llm-cost/forwarder/{name}.
COPY install/ install/

# The user the app runs as, uid and gid 10001. Fixed ids so a volume, a compose `user:` and a
# pod securityContext can name them. The code under /app stays root-owned and read-only to it;
# /app/data (config, secrets, the notes vault) and /app/fleet-memory are the writable paths.
# The code is compiled here because that user cannot write __pycache__ under /app.
ARG AGD_UID=10001
ARG AGD_GID=10001
RUN groupadd --gid "${AGD_GID}" agd \
    && useradd --uid "${AGD_UID}" --gid "${AGD_GID}" --home-dir /home/agd --create-home --shell /usr/sbin/nologin agd \
    && mkdir -p /app/data/themes /app/data/templates /app/fleet-memory \
    && chown -R "${AGD_UID}:${AGD_GID}" /app/data /app/fleet-memory \
    && python -m compileall -q backend agd_module_worker

ENV HOME=/home/agd
USER ${AGD_UID}:${AGD_GID}

EXPOSE 3000

CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "3000", "--no-access-log"]
