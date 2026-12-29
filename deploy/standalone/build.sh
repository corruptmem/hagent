#!/usr/bin/env bash
# Build the hagent image on a standalone host, from a repository checkout.
#
# Usage: deploy/standalone/build.sh
# The script runs scripts/package-app.sh and builds the image with Podman.
# It tags the image localhost/hagent:<version> and localhost/hagent:latest.
# The version comes from the file VERSION.
#
# The image also holds the commit and the build time (UTC), which the UI shows.
# The script reads the commit from git, with "-dirty" when the sources have
# changes. A folder with no .git has no commit. To set a value, put
# HAGENT_BUILD_COMMIT or HAGENT_BUILD_TIME (ISO 8601 with a time zone) in the
# environment.
#
# The base image: the Dockerfile sets BUILD_FROM to the HA Debian base
# image, and this script keeps that default. To use another base image,
# set BUILD_FROM in the environment, for example
# BUILD_FROM=ghcr.io/home-assistant/base-debian:trixie-2026.11.0.
#
# --format docker keeps the HEALTHCHECK of the Dockerfile. The OCI format
# has no health check.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
version="$(<"${root}/VERSION")"
context="$("${root}/scripts/package-app.sh" "${root}/build/standalone")"

args=(--format docker -t "localhost/hagent:${version}" -t localhost/hagent:latest)
if [[ -n "${BUILD_FROM:-}" ]]; then
  args+=(--build-arg "BUILD_FROM=${BUILD_FROM}")
fi
# Only the repository of this folder counts, not one of a parent folder.
commit="${HAGENT_BUILD_COMMIT:-}"
if [[ -z "${commit}" && -e "${root}/.git" ]] &&
  head="$(git -C "${root}" rev-parse --short=8 HEAD)" &&
  changes="$(git -C "${root}" status --porcelain)"; then
  commit="${head}${changes:+-dirty}"
fi
built_at="${HAGENT_BUILD_TIME:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"
args+=(--build-arg "HAGENT_BUILD_COMMIT=${commit}" --build-arg "HAGENT_BUILD_TIME=${built_at}")
podman build "${args[@]}" "${context}"
echo "built localhost/hagent:${version} (commit ${commit:-unknown}, ${built_at})"
