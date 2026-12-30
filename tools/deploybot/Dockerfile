# syntax=docker/dockerfile:1
#
# deploybot's image: servicemonitor's two stages (its Dockerfile says why), a builder with uv
# that installs the locked dependencies and a runtime with only the virtualenv and the code.
#
# Base images are pinned by digest (tags move); Renovate bumps the digests. Keep the two
# FROM lines identical so builder and runtime share one Python.

# ---------------------------------------------------------------------------- builder
FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.1@sha256:4a1f3666816dafadd20ceb71eac9a7d56d7ef30279f7d64048519ab901ada336 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /app

# Third-party dependencies only: this layer is rebuilt only when the lockfile changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=.python-version,target=.python-version \
    uv sync --locked --no-dev --no-install-project

# ---------------------------------------------------------------------------- runtime
FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS runtime

# Fixed, non-root UID/GID: predictable file ownership and Kubernetes `runAsNonRoot`.
# The base image's pip (with its vendored urllib3, msgpack, ...), ensurepip's bundled
# wheels and Debian's apt go: nothing installs at run time, so they are attack surface and
# scanner findings.
# Temporary: zlib1g, libzstd1, openssl, glibc and shadow come up to Debian's security fixes
# (CVE-2026-76844, CVE-2026-85091, CVE-2026-124851, CVE-2026-107494, CVE-2026-124709,
# CVE-2026-136270, CVE-2026-150246) before apt goes, because the base image isn't rebuilt
# with them yet. Drop each once Renovate moves the digest to an image that has zlib1g
# 1:1.3.dfsg+really1.3.1-1+deb13u1, libzstd1 1.5.7+dfsg-1+deb13u1, libssl3t64
# 3.5.10-1~deb13u1, libc6 2.41-12+deb13u6 and login.defs/passwd 1:4.17.5-0+deb13u1.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app \
 && apt-get update \
 && apt-get install --yes --no-install-recommends --only-upgrade zlib1g libzstd1 \
    openssl libssl3t64 openssl-provider-legacy libc6 libc-bin login.defs passwd \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall --yes --quiet pip \
 && rm -rf /usr/local/lib/python3.*/ensurepip \
 && dpkg --purge apt libapt-pkg7.0

WORKDIR /app

# Code and dependencies stay owned by root and only readable by `app`: a compromised
# process can't rewrite them. (.dockerignore keeps .env, tests and caches out.)
COPY --from=builder /opt/venv /opt/venv
COPY app ./app

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER app
# Only the probes (/healthz, /readyz: app/health.py): the bot opens its own connection to
# Slack (Socket Mode), so nothing else connects to it.
EXPOSE 8000

# Exec form, so SIGTERM reaches Python and the connection closes cleanly.
CMD ["python", "-m", "app.main"]
