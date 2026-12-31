#!/bin/sh
# The checks of the agent. They need no machine, no model and no Home Assistant.
#
# They run lint, format, types and tests.
set -eu
cd "$(dirname "$0")"
uv sync --frozen --quiet
uv run --no-sync ruff check . ../image ../scenes ../scenes/agent/hagent-cli --config pyproject.toml
uv run --no-sync ruff format --check . ../image ../scenes ../scenes/agent/hagent-cli --config pyproject.toml
# A cold mypy run can take as long as the tests. Wait for both on failure.
uv run --no-sync mypy &
types=$!
status=0
# The start of a worker costs CPU time. A small host uses 4 workers; a large one
# uses up to 6. Set HAGENT_AGENT_WORKERS to change it.
cpus=$(nproc)
workers=$((cpus < 4 ? 4 : cpus > 6 ? 6 : cpus))
uv run --no-sync pytest -c pyproject.toml -q -n "${HAGENT_AGENT_WORKERS:-$workers}" \
    --dist worksteal tests ../scenes/tests || status=$?
wait "$types" || status=$?
exit "$status"
