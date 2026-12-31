#!/bin/sh
# Build the machine image: image/out/machine.tar.xz, its SHA-256, its manifest and its
# template: a git bundle of /srv/agent, that hagent offers to older agents.
# It needs Docker with BuildKit, git and xz. The release uses this script too.
set -eu
cd "$(dirname "$0")/.."
out=image/out
mkdir -p "$out"
rm -f "$out"/machine.tar*

commit=$(git rev-parse HEAD)
[ -z "$(git status --porcelain)" ] || commit="$commit-dirty"
version=$(git describe --tags --match 'default-template-v*' --always --dirty)

docker buildx build --platform linux/amd64 --provenance=false --sbom=false \
    --file image/Dockerfile \
    --build-arg VERSION="$version" --build-arg COMMIT="$commit" \
    --build-arg SOURCE_DATE_EPOCH="$(git log -1 --format=%ct)" \
    --output "type=tar,dest=$out/machine.tar" .

# Docker leaves the folder / itself out of the file. Without it, an older Incus
# makes a / that only root can read. So the file gets this entry first.
empty=$(mktemp -d)
tar -cf "$out/whole.tar" -C "$empty" --mode=0755 --owner=0 --group=0 \
    --numeric-owner --mtime="@$(git log -1 --format=%ct)" .
rmdir "$empty"
tar -Af "$out/whole.tar" "$out/machine.tar"
mv "$out/whole.tar" "$out/machine.tar"

# The same bytes as in the image: hagent compares them.
tar -xOf "$out/machine.tar" etc/hagent-manifest.json > "$out/machine.tar.xz.manifest.json"
# The commit in the image, so a new agent and an older one have the same release.
agent=$(mktemp -d)
tar -xf "$out/machine.tar" -C "$agent" --no-same-owner srv/agent/.git
git --git-dir="$agent/srv/agent/.git" bundle create --quiet \
    "$PWD/$out/machine.tar.xz.template.bundle" main
rm -r "$agent"
xz -T0 -6 "$out/machine.tar"
(cd "$out" && sha256sum machine.tar.xz > machine.tar.xz.sha256)
ls -lh "$out"
cat "$out/machine.tar.xz.sha256"
