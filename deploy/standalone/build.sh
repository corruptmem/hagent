#!/usr/bin/env bash
# Build the hagent image on a standalone host, from a repository checkout.
#
# Usage: deploy/standalone/build.sh
# The script runs scripts/package-app.sh and builds the image with Podman.
# It tags the image localhost/hagent:<version> and localhost/hagent:latest.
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
version="$(sed -n 's/^version: "\(.*\)"$/\1/p' "${root}/hagent/config.yaml")"
context="$("${root}/scripts/package-app.sh" "${root}/build/standalone")"

args=(--format docker -t "localhost/hagent:${version}" -t localhost/hagent:latest)
if [[ -n "${BUILD_FROM:-}" ]]; then
  args+=(--build-arg "BUILD_FROM=${BUILD_FROM}")
fi
podman build "${args[@]}" "${context}"
echo "built localhost/hagent:${version}"
