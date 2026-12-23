#!/bin/sh
# The mmdebstrap customize hook: $1 is the root of the image.
set -eu
root=$1
lib=/usr/local/lib/hagent-agent
venv=$lib/venv

# apt for a machine whose egress allowlist allows deb.debian.org.
rm -f "$root/etc/apt/sources.list.d/"*.sources
cat > "$root/etc/apt/sources.list" <<SOURCES
deb http://deb.debian.org/debian $SUITE main
deb http://deb.debian.org/debian $SUITE-updates main
deb http://deb.debian.org/debian-security $SUITE-security main
SOURCES

# The files of this folder: units, the environment drop-in, profile.d.
cd /build/rootfs
find . -type f | sort | while read -r file; do
    install -D -m 0644 -o root -g root "$file" "$root/$file"
done
cd /

# /hagent is a plain folder that root owns (design-machine section 3.2,
# TASK-256). The outer shell mounts three read-only folders in it: ipc/ (the
# channel socket), bin/ (the tools of the app) and run/ (the env file and the
# metadata of section 3.6). run/ holds AGENTS.md for an agent program that
# starts in /root.
install -d -m 0755 -o root -g root "$root/hagent" "$root/hagent/ipc" \
    "$root/hagent/bin" "$root/hagent/run"
ln -sf /hagent/run/AGENTS.md "$root/root/AGENTS.md"
# hagent-cli by name. The app puts the program there (TASK-257).
ln -sf /hagent/bin/hagent-cli "$root/usr/local/bin/hagent-cli"

# The default agent: its source, the library hagent_machine, its venv and
# its starter instructions.
mkdir -p "$root$lib/src" "$root/etc/hagent-agent"
tar -xf /out/stage/agent.tar -C "$root$lib/src" --no-same-owner
install -m 0644 "$root$lib/src/hagent_agent/instructions.md" \
    "$root/etc/hagent-agent/instructions.md"
chroot "$root" python3 -m venv "$venv"
install -m 0644 /out/stage/requirements.txt "$root/tmp/requirements.txt"
chroot "$root" "$venv/bin/pip" install --quiet --no-cache-dir \
    --disable-pip-version-check --require-hashes --only-binary=:all: \
    --no-deps -r /tmp/requirements.txt
rm -f "$root/tmp/requirements.txt"
for site in "$root$venv"/lib/python3.*/site-packages; do
    echo "$lib/src" > "$site/hagent-agent.pth"
done
chroot "$root" "$venv/bin/python" -m compileall -q "$lib/src"

# The client library of code agents, for the code-agent runner
# (hagent-runner.service, design-machine section 20). A child of the runner
# adds this folder to its path when its Python 3.14 venv has no hagent.
mkdir -p "$root$lib/client"
tar -xf /out/stage/client.tar -C "$root$lib/client" --no-same-owner
mkdir -p "$root/etc/hagent-runner"

# uv, for the projects of the agent.
tar -xzf "/out/stage/uv-$UV_VERSION.tar.gz" -C /tmp
install -m 0755 /tmp/uv-x86_64-unknown-linux-gnu/uv \
    /tmp/uv-x86_64-unknown-linux-gnu/uvx "$root/usr/local/bin/"

chroot "$root" systemctl enable hagent-agent.service
# A container cannot load kernel modules: without the mask, each machine
# starts "degraded".
chroot "$root" systemctl mask systemd-modules-load.service

# mmdebstrap copies the hostname of the builder. The image template sets
# the name of the machine at its create.
echo machine > "$root/etc/hostname"

# Each machine gets its own machine ID at its first start.
: > "$root/etc/machine-id"
printf 'IMAGE_ALIAS=%s\nIMAGE_VERSION=%s\nSNAPSHOT=%s\n' \
    "$IMAGE_ALIAS" "$IMAGE_VERSION" "$SNAPSHOT" > "$root/etc/hagent-image"

# git, for the repositories of the agent (TASK-241.6). The app pushes a
# repository to a remote, never the machine: so the image has no git
# credential helper and no remote configuration. The check fails the build.
if [ -s "$root/etc/gitconfig" ]; then
    echo "the image has a system git configuration" >&2
    exit 1
fi
chroot "$root" sh -ec '
    git --version
    dir=$(mktemp -d)
    git -C "$dir" init -q -b main
    echo check > "$dir/file"
    git -C "$dir" add file
    git -C "$dir" -c user.name=build -c user.email=build@example.invalid \
        commit -q -m check
    test "$(git -C "$dir" rev-list --count HEAD)" = 1
    rm -r "$dir"
'

# The package lists of the build, for the record.
chroot "$root" dpkg-query -W -f '${Package} ${Version}\n' > /out/packages.txt
chroot "$root" "$venv/bin/pip" freeze --all --disable-pip-version-check \
    > /out/python-packages.txt
