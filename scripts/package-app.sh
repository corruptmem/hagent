#!/usr/bin/env bash
# Create the build context of the hagent image: one folder with everything
# that the image build reads.
#
# The Dockerfile is in deploy/standalone/, and the image needs the app
# sources and the UI sources. This script copies the image files and the
# sources into one folder.
#
# Usage: scripts/package-app.sh [OUTPUT_DIR]
# The default OUTPUT_DIR is build/app. The result is OUTPUT_DIR/hagent. The
# script prints this path. deploy/standalone/build.sh runs the script and
# builds the image from the folder.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="${1:-${root}/build/app}"
dest="${out}/hagent"

rm -rf "${dest}"
mkdir -p "${dest}/source/components/hagentd" "${dest}/source/client" \
  "${dest}/source/components/web" "${dest}/source/components/hagent-cli"

# The image files.
cp "${root}/deploy/standalone/Dockerfile" "${dest}/"
cp -R "${root}/deploy/standalone/rootfs" "${dest}/rootfs"

# The workspace files that uv needs for a frozen install.
cp "${root}/pyproject.toml" "${root}/uv.lock" "${root}/.python-version" \
  "${dest}/source/"
cp "${root}/components/hagentd/pyproject.toml" "${dest}/source/components/hagentd/"
cp -R "${root}/components/hagentd/src" "${dest}/source/components/hagentd/src"
# The client library is a member of the uv workspace, so uv reads its
# project file. The app does not import it. The machine image holds it
# (deploy/machine/image/build.sh).
cp "${root}/client/pyproject.toml" "${dest}/source/client/"

# The UI sources, without the local install and build output.
tar -C "${root}/components/web" \
  --exclude=./node_modules --exclude=./dist --exclude='*.tsbuildinfo' \
  -cf - . | tar -C "${dest}/source/components/web" -xf -

# hagent-cli, without its build output.
tar -C "${root}/components/hagent-cli" \
  --exclude=./target --exclude=./dist \
  -cf - . | tar -C "${dest}/source/components/hagent-cli" -xf -

# No caches in the build context.
find "${dest}/source" -name __pycache__ -type d -prune -exec rm -rf {} +

echo "${dest}"
