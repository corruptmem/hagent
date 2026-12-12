#!/usr/bin/env bash
# Build the default machine image (TASK-210.8).
#
# Usage: deploy/machine/image/build.sh [output folder]
#
# The script runs mmdebstrap in a builder container (pins.env: BUILDER, by
# digest). Every Debian package comes from one snapshot of
# snapshot.debian.org (SNAPSHOT). The Python packages of the default agent
# come from machine-agent/uv.lock, with hashes. uv comes from its GitHub
# release, with a hash. SOURCE_DATE_EPOCH is the snapshot time, so two
# builds with the same pins give the same files and the same fingerprint.
#
# The build needs network access (Debian snapshot, PyPI, GitHub) and
# Docker or Podman. Set CONTAINER_ENGINE to choose one. The machine does
# not need network access at run time: the image holds every file of the
# default agent.
#
# Output: <folder>/meta.tar.xz, <folder>/rootfs.tar.xz and
# <folder>/fingerprint. Import on the sandbox host:
#
#   sudo incus image import meta.tar.xz rootfs.tar.xz --alias hagent-default
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../../.." && pwd)
# shellcheck source=pins.env
. "$here/pins.env"
out=$(mkdir -p "${1:-$repo/build/machine-image}" && cd "${1:-$repo/build/machine-image}" && pwd)
stage="$out/stage"
mkdir -p "$stage"

engine=${CONTAINER_ENGINE:-}
if [ -z "$engine" ]; then
    engine=$(command -v podman || command -v docker || true)
fi
if [ -z "$engine" ]; then
    echo "build.sh: Docker or Podman is necessary" >&2
    exit 1
fi

# The Python packages of the default agent, with hashes.
uv export --project "$repo/machine-agent" --frozen --no-dev --no-emit-project \
    --format requirements-txt --output-file "$stage/requirements.txt" --quiet

# The source of the default agent, of the channel library
# (hagent_machine) and of the code-agent runner (hagent_runner), without
# caches. The modes and owners are fixed, so the umask of the checkout does
# not change the image.
tar -C "$repo/machine-agent/src" --sort=name --exclude=__pycache__ \
    --owner=0 --group=0 --numeric-owner --mode=u=rwX,go=rX \
    -cf "$stage/agent.tar" hagent_agent hagent_machine hagent_runner

# The client library of code agents (hagent) for the runner. It needs
# Python 3.14, so it is not on the path of the venv of the image.
tar -C "$repo/client/src" --sort=name --exclude=__pycache__ \
    --owner=0 --group=0 --numeric-owner --mode=u=rwX,go=rX \
    -cf "$stage/client.tar" hagent

# uv, checked against its pinned hash.
uv_tar="$stage/uv-$UV_VERSION.tar.gz"
if ! echo "$UV_SHA256  $uv_tar" | sha256sum -c --quiet 2>/dev/null; then
    curl -fsSL -o "$uv_tar" \
        "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz"
    echo "$UV_SHA256  $uv_tar" | sha256sum -c --quiet
fi

# mmdebstrap needs mounts in the target (root mode), so the builder runs
# privileged. It writes only into the output folder.
"$engine" run --rm --privileged \
    -v "$here:/build:ro" \
    -v "$out:/out" \
    -e SNAPSHOT="$SNAPSHOT" -e SUITE="$SUITE" \
    -e IMAGE_VERSION="$IMAGE_VERSION" -e IMAGE_ALIAS="$IMAGE_ALIAS" \
    -e UV_VERSION="$UV_VERSION" \
    "$BUILDER" /build/inside.sh

echo "image: $out/meta.tar.xz $out/rootfs.tar.xz"
echo "fingerprint: $(cat "$out/fingerprint")"
