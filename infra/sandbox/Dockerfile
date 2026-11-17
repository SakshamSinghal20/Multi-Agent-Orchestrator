# The Code agent's sandbox (backend/app/assistant/workspace.py): languages and common libraries, preinstalled because commands run
# with no network. Build: docker build -t orchestrator-sandbox infra/sandbox
FROM node:22-bookworm-slim
# Go from go.dev rather than Debian, whose golang-go is 1.19; the checksums are go.dev's, checked before unpacking.
ARG GO_VERSION=1.27.4
ARG GO_SHA256_AMD64=7226736c2339719cda28fbf3a54d71aa63bcefe376e98cef00034268dab24840
ARG GO_SHA256_ARM64=3392582988a273a87ab5043ee1b2c9c17a2c3c00580bf9326c47a2e0aaaeac92
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip python3-venv python3-numpy python3-pandas python3-pytest python3-requests \
        build-essential default-jdk-headless ca-certificates curl \
    && sum=$([ "$TARGETARCH" = arm64 ] && echo "$GO_SHA256_ARM64" || echo "$GO_SHA256_AMD64") \
    && curl -fsSL -o /tmp/go.tgz "https://go.dev/dl/go${GO_VERSION}.linux-${TARGETARCH}.tar.gz" \
    && echo "$sum  /tmp/go.tgz" | sha256sum -c - \
    && tar -C /usr/local -xzf /tmp/go.tgz && rm /tmp/go.tgz \
    && apt-get purge -y curl && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/bin/python3 /usr/local/bin/python \
    && npm install -g typescript@5.9.3 tsx@4.20.6 && npm cache clean --force
# The root filesystem is read-only at run time; /workspace and /tmp are size-limited tmpfs mounts.
ENV PATH=/usr/local/go/bin:$PATH HOME=/tmp GOCACHE=/tmp/go-cache GOTOOLCHAIN=local GOPATH=/tmp/go npm_config_cache=/tmp/npm PYTHONDONTWRITEBYTECODE=1
USER node
WORKDIR /workspace
