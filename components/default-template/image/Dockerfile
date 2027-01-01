# The root file system of a hagent machine: Debian with systemd, the basic
# tools and the agent in /srv/agent. image/build.sh makes one tar file of it.

FROM ghcr.io/astral-sh/uv:0.13.0@sha256:cdc6093146eb3ff6a40107b38f008b789e050e77ad87865e381d9917da55a168 AS uv

FROM debian:trixie@sha256:db311a288aef4e4e0a3c2c1de9a948150774c7a16ac449fc117c899faff8902c AS debian

# The files of this repository, with the same modes on each build host. COPY
# --chmod cannot do this: an older BuildKit takes the x from the folders.
FROM debian AS files
COPY image/rootfs/ /files/rootfs/
COPY LICENSE agentd/ /files/agent/
COPY image/template/ /files/agent/image/
# The files outside /srv/agent that an older machine takes with a release
# (image/template/UPDATE.md). The other ones belong to a new machine only.
RUN mkdir -p /files/agent/image/rootfs; \
    cd /files/rootfs; \
    cp --parents etc/tmux.conf etc/profile.d/hagent.sh \
        etc/systemd/system/agentd.service \
        etc/systemd/system/service.d/10-hagent-env.conf \
        /files/agent/image/rootfs/; \
    chmod -R u=rwX,go=rX /files

FROM debian
SHELL ["/bin/sh", "-euc"]
ENV DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

# Each Debian package comes from the archive as it was at this time. It must
# not be older than the base image above.
ARG SNAPSHOT=20261222T000000Z
RUN rm -f /etc/apt/sources.list.d/*; \
    archive=http://snapshot.debian.org/archive; \
    for source in "debian/$SNAPSHOT trixie" "debian/$SNAPSHOT trixie-updates" \
        "debian-security/$SNAPSHOT trixie-security"; do \
        echo "deb $archive/$source main"; \
    done > /etc/apt/sources.list; \
    apt="apt-get -qq -o Acquire::Check-Valid-Until=false -o Acquire::Retries=5"; \
    $apt update; \
    $apt dist-upgrade -y --no-install-recommends; \
    $apt install -y --no-install-recommends \
        ca-certificates curl dbus git iproute2 jq less procps python3 \
        python3-venv ripgrep systemd-sysv tmux tzdata util-linux-extra; \
    apt-get clean; \
    # The base image is made for Docker. A machine is a normal system: apt \
    # must start a service that it installs. \
    rm -f /usr/sbin/policy-rc.d /etc/apt/apt.conf.d/docker-* \
        /etc/dpkg/dpkg.cfg.d/docker*; \
    rm -rf /var/lib/apt/lists/* /var/log/apt /var/log/dpkg.log \
        /var/log/alternatives.log /var/cache/debconf/*-old /var/lib/dpkg/*-old

COPY --from=uv /uv /uvx /usr/local/bin/
COPY --from=files /files/rootfs/ /

# The parts that hagent needs (README.md, "The contract with hagent").
RUN mkdir -p /hagent/ipc /hagent/bin /hagent/run; \
    ln -s /hagent/bin/hagent-cli /usr/local/bin/hagent-cli; \
    ln -s /srv/agent/.venv/bin/agent-cli /usr/local/bin/agent-cli; \
    ln -s /hagent/run/AGENTS.md /root/AGENTS.md; \
    # A container cannot load kernel modules. \
    systemctl mask systemd-modules-load.service; \
    # /tmp stays on the disk. The tmpfs of systemd takes the memory of the \
    # machine, and one large folder there can stop the agent. \
    systemctl mask tmp.mount; \
    systemctl enable agentd.service agent-origin.service

# The packages of the agent. uv checks the hash of each one and takes only
# wheels, so no package runs a build script.
WORKDIR /srv/agent
ENV UV_PYTHON=/usr/bin/python3 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 UV_NO_CACHE=1
COPY --from=files /files/agent/pyproject.toml /files/agent/uv.lock ./
RUN uv sync --frozen --no-dev --no-build --no-install-project

# The agent. Its repository starts with one commit, without the history of the
# source repository: that holds the tests and the development tools.
COPY --from=files /files/agent/ ./
ARG VERSION COMMIT SOURCE_DATE_EPOCH
# The script of the manifest is mounted for this step only: it is not in the image.
RUN --mount=type=bind,source=image/manifest.py,target=/mnt/manifest.py \
    uv sync --frozen --no-dev; \
    .venv/bin/python -c 'import agentd, agent_cli.__main__'; \
    export GIT_AUTHOR_DATE="@$SOURCE_DATE_EPOCH +0000"; \
    export GIT_COMMITTER_DATE="$GIT_AUTHOR_DATE"; \
    git init --quiet --initial-branch=main; \
    git config user.name "hagent agent"; \
    git config user.email "agent@hagent.invalid"; \
    git add --all; \
    # hagent finds the release of an agent with this text (machine/releases.py). \
    git commit --quiet -m "Start from hagent/components/default-template $VERSION" \
        -m "Source-Commit: $COMMIT"; \
    # IMAGE_VERSION is the version of the contract with hagent. \
    printf 'IMAGE_VERSION=12\nSOURCE=hagent/components/default-template\nRELEASE=%s\nCOMMIT=%s\n' \
        "$VERSION" "$COMMIT" > /etc/hagent-image; \
    # The skills and the settings of this agent, for the page of a new agent. \
    .venv/bin/python /mnt/manifest.py > /etc/hagent-manifest.json; \
    rm -rf /tmp/* /root/.cache /root/.local /root/.config .venv/.lock
