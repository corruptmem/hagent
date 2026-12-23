#!/bin/sh
# The checks of this repository. They need no machine, no model and no Home
# Assistant.
#
# ./check.sh      lint, format and tests in one process: about 250 MiB. Use
#                 this form in a machine.
# ./check.sh all  also the types (mypy), and the tests in 4 processes. mypy
#                 needs about 1 GiB, which is the whole memory of a normal
#                 machine. There, the kernel can stop the agent.
set -eu
cd "$(dirname "$0")"
uv sync --frozen --quiet
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
if [ "${1:-}" = all ]; then
    uv run --no-sync mypy
    uv run --no-sync pytest -q -n 4
else
    uv run --no-sync pytest -q
fi
