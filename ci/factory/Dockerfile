# Loomex factory image for claude-wiki-skill: Python 3 + git + bash for offline lane tests.
ARG BASE_IMAGE=debian:bookworm-slim
FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive

RUN set -eu; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates git python3; \
    rm -rf /var/lib/apt/lists/*; \
    python3 --version; \
    git --version

# Actions run as uid 65532 without network
RUN set -eu; \
    (getent passwd 65532 >/dev/null || useradd -u 65532 -m -d /home/fp -s /bin/bash fp)
USER 65532:65532
