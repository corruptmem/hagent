# The agent of the playground: the tools of a machine, without systemd.
FROM ghcr.io/astral-sh/uv:0.13.0@sha256:cdc6093146eb3ff6a40107b38f008b789e050e77ad87865e381d9917da55a168 AS uv

FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
RUN apt-get -qq update && apt-get -qq install -y --no-install-recommends \
        ca-certificates curl git iproute2 jq less procps python3 python3-venv \
        tmux \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /uvx /usr/local/bin/
ENV UV_PYTHON=/usr/bin/python3 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /srv/agent
COPY agentd/pyproject.toml agentd/uv.lock ./
RUN uv sync --frozen --no-dev --no-build --no-install-project
COPY agentd/src ./src
RUN uv sync --frozen --no-dev
COPY --chmod=755 playground/agent/hagent-cli /hagent/bin/hagent-cli
COPY image/rootfs/etc/tmux.conf /etc/tmux.conf
COPY playground/agent/run.py /playground/run.py
RUN ln -s /hagent/bin/hagent-cli /usr/local/bin/hagent-cli
CMD [".venv/bin/python", "-u", "/playground/run.py"]
