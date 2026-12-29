#!/bin/sh
# Play the scenes. The arguments go to run.py. The report is in the folder out.
set -eu
cd "$(dirname "$0")"
mkdir -p out
trap 'docker-compose down --volumes --timeout 2 2> /dev/null' EXIT
SCENES="$*" docker-compose up --build --quiet-pull --attach hub --no-log-prefix \
    --exit-code-from hub
