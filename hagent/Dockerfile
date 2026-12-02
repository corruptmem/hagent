# The hagent app image (amd64).
#
# Build context: a folder that scripts/package-app.sh creates. It holds this
# file, rootfs/ and source/ (a copy of the repository sources).
#
# Base: the HA Debian base image (glibc, s6-overlay, bashio). sqlite-vec
# publishes manylinux wheels only, so the HA Alpine image cannot install it
# (spike task-1).
# Python: a uv-managed CPython (python-build-standalone). Its SQLite has
# extension loading and FTS5 turned on.
#
# The Supervisor builds a local app without build.yaml, so it passes no
# BUILD_FROM argument and the default below applies.
ARG BUILD_FROM=ghcr.io/home-assistant/base-debian:trixie-2026.11.0

# --- Stage 1: the management UI -------------------------------------------
FROM node:24.22.3-trixie-slim AS ui
WORKDIR /src/frontend
COPY source/frontend/package.json source/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY source/frontend/ ./
RUN npm run build

# --- Stage 2: uv ---------------------------------------------------------
FROM ghcr.io/astral-sh/uv:0.13.0 AS uv

# --- Stage 3: the sandbox root file system ---------------------------------
# A separate read-only tree for the code sandbox (design section 19.1):
# Debian trixie with bash, coreutils, ripgrep, Python 3, pandas, numpy and scipy from
# the Debian archive. The app copies it to /opt/sandbox-root. Sandboxed
# code sees only this tree and its own workspace.
FROM debian:trixie-slim AS sandbox-root
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash coreutils ripgrep python3 python3-numpy python3-pandas python3-scipy \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/* /var/log/* \
        /usr/share/doc /usr/share/man /usr/share/locale \
    # Mount points for bwrap. The tree is read-only at run time, and the
    # sandbox user cannot create them.
    && mkdir -p /workspace /proc /dev /tmp \
    # No account data from the image is needed in the sandbox.
    && printf 'root:x:0:0::/:/usr/sbin/nologin\nsandbox:x:1000:1000::/tmp:/bin/bash\n' > /etc/passwd \
    && printf 'root:x:0:\nsandbox:x:1000:\n' > /etc/group

# --- Stage 4: the app ----------------------------------------------------
FROM ${BUILD_FROM}

ARG PYTHON_VERSION=3.14.8

ENV UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_PREFERENCE=only-managed \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:${PATH} \
    PYTHONUNBUFFERED=1 \
    # s6-overlay waits this many milliseconds for the hagent service after
    # SIGTERM (TASK-135). It is longer than the watchdog of the app (20 s)
    # and shorter than the ``timeout`` of config.yaml (40 s).
    S6_SERVICES_GRACETIME=25000 \
    S6_KILL_GRACETIME=3000

COPY --from=uv /uv /usr/local/bin/uv

# The code sandbox: bwrap (bubblewrap), util-linux (setpriv, prlimit,
# choom, chrt) and keyutils (keyctl: a new session keyring for each run)
# start each run. hagent/apparmor.txt lets only /usr/bin/bwrap make a user
# namespace and mount. git fetches skill imports from a Git repository
# (design section 13.7).
RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap util-linux keyutils \
        git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=sandbox-root / /opt/sandbox-root/

RUN uv python install "${PYTHON_VERSION}"

# The CPython 3.14 of code agents (design-code-first 8.1): a uv-managed
# build in the sandbox root, at /opt/python/3.14 in the sandbox. The link
# 3.14 is relative, so the same path works in the sandbox and, under
# /opt/sandbox-root, for uv in the app. The uv build ships a .pyc file for
# each standard library module, so the read-only root needs no compile
# step. pip goes away: the sandbox has no pip and no uv on its path. The
# mount points of the worker binds go into the root, because bwrap cannot
# make them in a read-only root.
RUN UV_PYTHON_INSTALL_DIR=/opt/sandbox-root/opt/python \
        uv python install --no-bin "${PYTHON_VERSION}" \
    && cd /opt/sandbox-root/opt/python \
    && build="$(echo cpython-${PYTHON_VERSION}-linux-*)" \
    && test -d "${build}" \
    && ln -s "${build}" 3.14 \
    && rm -rf .lock .cache .temp \
        3.14/bin/pip* 3.14/lib/python3.14/site-packages/pip \
        3.14/lib/python3.14/site-packages/pip-* \
        3.14/lib/python3.14/ensurepip \
    && ln -s ../../../opt/python/3.14/bin/python3.14 \
        /opt/sandbox-root/usr/local/bin/python3.14 \
    && mkdir -p /opt/sandbox-root/code /opt/sandbox-root/repo \
        /opt/sandbox-root/env /opt/sandbox-root/shared/skills \
    # Checks: the version, the stdlib .pyc files, no pip or uv.
    && 3.14/bin/python3.14 -c 'import sys; assert sys.version_info[:2] == (3, 14)' \
    && test -f 3.14/lib/python3.14/__pycache__/os.cpython-314.pyc \
    && test -f 3.14/lib/python3.14/json/__pycache__/decoder.cpython-314.pyc \
    && ! ls 3.14/bin | grep -Eqx 'pip[0-9.]*|uv|uvx' \
    && ! 3.14/bin/python3.14 -c 'import pip' 2>/dev/null \
    && ! ls /opt/sandbox-root/usr/bin /opt/sandbox-root/usr/local/bin \
        | grep -Eqx 'pip[0-9.]*|uv|uvx'

# /opt/hagent keeps the layout of the repository. The app finds the UI in
# frontend/dist next to app/, the same path as in a source checkout.
WORKDIR /opt/hagent

# Dependencies first, so that a source change does not reinstall them.
COPY source/pyproject.toml source/uv.lock source/.python-version ./
COPY source/app/pyproject.toml app/pyproject.toml
COPY source/client/pyproject.toml client/pyproject.toml
RUN uv sync --frozen --no-dev --package hagent-app --no-install-workspace \
        --python "${PYTHON_VERSION}"

COPY source/app/src app/src
COPY source/client client
# The built-in reference store is built from these documents on
# each start (task-31.3). The app finds them in docs/ next to app/.
COPY source/docs docs
# The read-only skill library of code agents (TASK-115). The app finds it
# in skills-library/ next to app/.
COPY source/skills-library skills-library
RUN uv sync --frozen --no-dev --package hagent-app --python "${PYTHON_VERSION}"

# The wheel of the client library of code agents (design-code-first 10.3).
# The base template of the agent environments pins its path and its hash.
# The app builds it with fixed bytes; the check below stops the image build
# when the hash in the template lock is not the hash of this wheel, and when
# the skill library lacks a skill of the default set (TASK-115).
RUN python -m hagent_app.code.wheel /opt/hagent/wheels \
    && python -c 'from hagent_app.code import wheel; \
from hagent_app.envs import template; \
assert wheel.wheel_hash().encode() in template().lock, "stale template lock"' \
    && test -f /opt/hagent/wheels/hagent-0.0.0-py3-none-any.whl \
    && python -c 'from hagent_app.skills_library import check_library; \
assert check_library(), "the skill library lacks the default set"'

COPY --from=ui /src/frontend/dist frontend/dist
COPY rootfs /
# A copy over SMB (the Samba share) can drop the executable bit.
RUN chmod a+x /etc/s6-overlay/s6-rc.d/hagent/run \
        /etc/s6-overlay/s6-rc.d/hagent/finish

# s6 runs the service as root. The app stores all data in /data.
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import socket; socket.create_connection(('127.0.0.1', 8099), 5).close()"]

LABEL io.hass.type="app" \
      io.hass.arch="amd64"
