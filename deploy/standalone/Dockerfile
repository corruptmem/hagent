# The hagent app image (amd64).
#
# Build context: a folder that scripts/package-app.sh creates. It holds this
# file, rootfs/ and source/ (a copy of the repository sources).
#
# Base: the HA Debian base image. It gives glibc, s6-overlay (the process
# supervisor, PID 1) and bashio (the log functions of the service scripts).
# Python: a uv-managed CPython (python-build-standalone). Its SQLite has
# FTS5 turned on.
#
# deploy/standalone/build.sh passes BUILD_FROM only when the operator sets
# it. Else the default below applies.
ARG BUILD_FROM=ghcr.io/home-assistant/base-debian:trixie-2026.11.0

# --- Stage 1: the management UI -------------------------------------------
FROM node:24.22.3-trixie-slim AS ui
WORKDIR /src/components/web
COPY source/components/web/package.json source/components/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY source/components/web/ ./
RUN npm run build

# --- Stage 2: hagent-cli, the program of the machines ---------------------
# rust:1.100.1-slim-trixie. rust-toolchain.toml names the same version. The
# result is a static musl program, so the base of this stage does not matter
# to a machine.
FROM rust:1.100.1-slim-trixie@sha256:bdf548b9314415469f081d13981d641e7720fb716ca288af2006993cdf8fd819 AS cli
WORKDIR /src/components/hagent-cli
COPY source/components/hagent-cli/ ./
RUN rustup target add x86_64-unknown-linux-musl \
    && cargo build --locked --release

# --- Stage 3: uv ---------------------------------------------------------
FROM ghcr.io/astral-sh/uv:0.13.0 AS uv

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
    PYTHONUNBUFFERED=1

COPY --from=uv /uv /usr/local/bin/uv

# git fetches skill imports (design section 13.7) and pushes the repositories of the machine agents.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN uv python install "${PYTHON_VERSION}"

# /opt/hagent keeps the layout of the repository. The app finds the UI in
# components/web/dist next to components/hagentd/, the same path as in a source
# checkout.
WORKDIR /opt/hagent

# Dependencies first, so that a source change does not reinstall them.
COPY source/pyproject.toml source/uv.lock source/.python-version ./
COPY source/components/hagentd/pyproject.toml components/hagentd/pyproject.toml
RUN uv sync --frozen --no-dev --package hagent-app --no-install-workspace \
        --python "${PYTHON_VERSION}"

COPY source/components/hagentd/src components/hagentd/src
RUN uv sync --frozen --no-dev --package hagent-app --python "${PYTHON_VERSION}"

COPY --from=ui /src/components/web/dist components/web/dist
COPY --from=cli \
    /src/components/hagent-cli/target/x86_64-unknown-linux-musl/release/hagent-cli \
    components/hagent-cli/dist/hagent-cli
COPY rootfs /

# The version and the build data that the UI shows (TASK-285). They change with
# each build, so they come last: the layers above stay in the cache.
COPY source/VERSION ./
ARG HAGENT_BUILD_COMMIT=""
ARG HAGENT_BUILD_TIME=""
# Podman takes an ENV layer from the cache also when a build argument changed,
# so the image would keep the old values. A RUN step has the arguments in its
# cache key, and each layer below it is then new too.
RUN : "${HAGENT_BUILD_COMMIT}" "${HAGENT_BUILD_TIME}"
ENV HAGENT_BUILD_COMMIT=${HAGENT_BUILD_COMMIT} \
    HAGENT_BUILD_TIME=${HAGENT_BUILD_TIME}

# s6 runs the service as root. The app stores all data in /data.
#
# The health command fails only when the event loop of the app does not answer in 30 s
# (hagent_app/health.py). A start or a stop is no failure. hagent.container ends the
# container after 5 failures in a row, so after 5 to 8 minutes with no answer. A loaded
# computer needs the long times: a failure of one check must not matter.
#
# The app writes its port to this file when it listens, and the command reads it. The
# file is in the container, so a new container starts without it.
ENV HAGENT_PORT_FILE=/run/hagent.port
HEALTHCHECK --interval=60s --timeout=45s --start-period=60s --retries=5 \
    CMD ["python", "-m", "hagent_app.health", "30"]
