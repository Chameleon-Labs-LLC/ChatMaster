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

FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f

# Security: the base image still ships zlib1g 1:1.3.dfsg+really1.3.1-1+b1
# (CVE-2026-76844, CVE-2026-85091, both High). The fix, +deb13u1, is in
# trixie-security, which the official image already lists in its apt sources.
# It also ships libc6 2.41-12+deb13u4, affected by CVE-2026-136270
# (OUTPUT_CHARSET is passed unsanitized to setuid programs) and CVE-2026-126765
# (glob double free); +deb13u6 in trixie-security fixes both.
# shadow (passwd, login.defs) 1:4.17.4-2 is affected by CVE-2026-150246 (High:
# usermod and friends take an argument starting with "--prefix=" as the
# account-database prefix, a local root escalation with a symlink race);
# 1:4.17.5-0+deb13u1 in trixie-security (DSA-6714-1) fixes it.
# Upgrade only those packages; drop this layer once a base digest ships them.
# Fail closed: --error-on=any stops a partial index refresh from passing, and
# the version checks stop the build if a fixed package did not install.
RUN apt-get update --error-on=any \
    && apt-get install -y --no-install-recommends --only-upgrade zlib1g libc6 libc-bin passwd login.defs \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' zlib1g)" ge '1:1.3.dfsg+really1.3.1-1+deb13u1' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc6)" ge '2.41-12+deb13u6' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc-bin)" ge '2.41-12+deb13u6' \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' passwd)" ge '1:4.17.5-0+deb13u1' \
    && { ! dpkg-query -W login.defs >/dev/null 2>&1 \
         || dpkg --compare-versions "$(dpkg-query -W -f='${Version}' login.defs)" ge '1:4.17.5-0+deb13u1'; } \
    && rm -rf /var/lib/apt/lists/*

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
