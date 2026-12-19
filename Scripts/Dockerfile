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

# Security: this base (Debian 13.8, built 2026-12-19) already ships every fixed
# package that earlier versions of this file upgraded by hand from
# trixie-security (zlib1g, libc6/libc-bin, passwd/login.defs), and also
# openssl/libssl3t64 3.5.10-1~deb13u1 and libzstd1 1.5.7+dfsg-1+deb13u1.
# When a later CVE lands in a base package before a new digest ships the fix,
# add a fail-closed "apt-get install --only-upgrade" layer here; git history of
# this file (v0.27.3) has the pattern.

WORKDIR /app

# Install dependencies first so code changes don't invalidate this layer
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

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
