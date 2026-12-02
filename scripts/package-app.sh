#!/usr/bin/env bash
# Create a self-contained hagent app folder for a local HA app install.
#
# The Supervisor builds a local app with the app folder as the Docker build
# context. The image needs the app sources and the UI sources, which are
# outside hagent/. This script copies hagent/ and the sources into one
# folder.
#
# Usage: scripts/package-app.sh [OUTPUT_DIR]
# The default OUTPUT_DIR is build/app. The result is OUTPUT_DIR/hagent.
# Copy that folder into the local apps folder of HA. The Samba share and the
# SSH app show it as "local_apps" (/local_apps/hagent) or, on older
# versions, as "addons" (/addons/hagent).
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
out="${1:-${root}/build/app}"
dest="${out}/hagent"

rm -rf "${dest}"
mkdir -p "${dest}/source/app" "${dest}/source/frontend"

# The app folder: config.yaml, Dockerfile, rootfs/, DOCS.md and the rest.
cp -R "${root}/hagent/." "${dest}/"

# The workspace files that uv needs for a frozen install.
cp "${root}/pyproject.toml" "${root}/uv.lock" "${root}/.python-version" \
  "${dest}/source/"
cp "${root}/app/pyproject.toml" "${dest}/source/app/"
cp -R "${root}/app/src" "${dest}/source/app/src"
# The client library of code agents (task-66.5): a workspace member, and
# the source of the wheel in the image.
mkdir -p "${dest}/source/client"
cp "${root}/client/pyproject.toml" "${root}/client/README.md" "${dest}/source/client/"
cp -R "${root}/client/src" "${dest}/source/client/src"

# The documents for the built-in reference store (task-31.3).
mkdir -p "${dest}/source/docs"
cp "${root}/docs/"*.md "${dest}/source/docs/"

# The read-only skill library of code agents (TASK-115), with the licence
# file of each adapted skill.
cp -R "${root}/skills-library" "${dest}/source/skills-library"

# The UI sources, without the local install and build output.
tar -C "${root}/frontend" \
  --exclude=./node_modules --exclude=./dist --exclude='*.tsbuildinfo' \
  -cf - . | tar -C "${dest}/source/frontend" -xf -

# No caches in the build context.
find "${dest}/source" -name __pycache__ -type d -prune -exec rm -rf {} +

echo "${dest}"
