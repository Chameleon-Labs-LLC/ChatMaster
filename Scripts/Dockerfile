# Dockerfile for the ChatMaster Discord bot.
# Build from the repository root:
#   docker build -f Scripts/Dockerfile .
# or use Scripts/docker-compose.yml, which sets the context for you.
#
# Base image: the official python slim image (Debian 13 "trixie"), pinned to
# the multi-arch index digest so every build starts from the exact same base.
# Python 3.14 is the newest minor for which every package in requirements.txt
# ships Linux wheels (3.15 does not yet), and it has the longest remaining
# security-support window (upstream EOL 2030-10).
# To move to a newer base, replace the digest with the current one for the tag:
#   docker buildx imagetools inspect python:3.14-slim
# (or read "docker-content-digest" from the registry manifest), then rerun
#   snyk container test python:3.14-slim@sha256:<digest> --file=Scripts/Dockerfile

FROM python:3.14-slim@sha256:ad4308641c214dd1e98c87ff6cc8e1454c4510d75a2ca9ad6669ae86e5dd558a

# Security: this base (Debian 13.8, built 2026-12-19) ships the packages that
# earlier versions of this file upgraded by hand from trixie-security
# (zlib1g, libc6/libc-bin and passwd/login.defs), plus fixed openssl and libzstd.
# Checked on amd64, arm64, arm/v7, 386 and s390x. The arm/v5, ppc64le and
# riscv64 images under the same digest still have the old shadow package
# (CVE-2026-150246), so this check stops a build there, and after any later
# change to a base that lacks a fix. It needs no network.
# If a CVE fix reaches trixie-security before a new base ships it, add an
# "apt-get install --only-upgrade" step before the check (v0.27.3 has one).
RUN set -e; \
    for want in \
        'libssl3t64 3.5.10-1~deb13u1' \
        'openssl 3.5.10-1~deb13u1' \
        'libzstd1 1.5.7+dfsg-1+deb13u1' \
        'zlib1g 1:1.3.dfsg+really1.3.1-1+deb13u1' \
        'libc6 2.41-12+deb13u6' \
        'libc-bin 2.41-12+deb13u6' \
        'passwd 1:4.17.5-0+deb13u1' \
        'login.defs 1:4.17.5-0+deb13u1'; \
    do \
        set -- $want; \
        have="$(dpkg-query -W -f='${Version}' "$1")"; \
        dpkg --compare-versions "$have" ge "$2" \
            || { echo "$1 $have is older than the fixed version $2" >&2; exit 1; }; \
    done

WORKDIR /app

# Install dependencies first so code changes don't invalidate this layer.
# requirements.txt is the hashed lock generated from requirements.in (#134):
# --require-hashes makes pip refuse any package the lock doesn't pin and hash.
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

# Application code and runtime data
COPY main.py .
COPY VERSION .
COPY config.example.yaml .
COPY app/ app/
COPY data/ data/
COPY assets/ assets/

# Configuration: AppConfig prefers /app/config.yaml (mount your own),
# falling back to config.example.yaml plus the DISCORD_TOKEN env var.
CMD ["python", "main.py"]
