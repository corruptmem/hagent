# Probe image for spike task-34.
#
# Stage "rootfs" builds the sandbox root file system: Debian trixie slim
# with bash, Python 3, pandas, numpy and scipy from the Debian archive.
# Stage "app" stands in for the hagent app image: the same HA base image,
# plus bwrap (bubblewrap) and util-linux (setpriv, prlimit, choom). The app
# side runs the probe with a uv-managed Python 3.14 and pydantic-ai-harness,
# the same versions as the app.
#
# run.sh measures the size increase from the "rootfs" stage alone.

ARG BUILD_FROM=ghcr.io/home-assistant/base-debian:trixie-2026.11.0

# --- the sandbox root file system ---------------------------------------
FROM debian:trixie-slim AS rootfs
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash coreutils python3 python3-numpy python3-pandas python3-scipy \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/* /var/log/* \
        /usr/share/doc /usr/share/man /usr/share/locale \
    # Mount points for bwrap. The tree is read-only at run time, and the
    # sandbox user cannot create them.
    && mkdir -p /workspace /proc /dev /tmp \
    # No account data from the image is needed in the sandbox.
    && printf 'root:x:0:0::/:/usr/sbin/nologin\nsandbox:x:1000:1000::/workspace:/bin/bash\n' > /etc/passwd \
    && printf 'root:x:0:\nsandbox:x:1000:\n' > /etc/group

FROM ghcr.io/astral-sh/uv:0.13.0 AS uv

# --- the app stand-in ----------------------------------------------------
FROM ${BUILD_FROM} AS app
RUN apt-get update \
    && apt-get install -y --no-install-recommends bubblewrap util-linux procps \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_NO_CACHE=1 PATH=/opt/venv/bin:${PATH}
RUN uv venv /opt/venv --python 3.14.8 \
    && uv pip install --python /opt/venv/bin/python pydantic-ai-harness==0.68.0
COPY --from=rootfs / /opt/sandbox-root/
COPY sandbox.py probe.py /probe/
