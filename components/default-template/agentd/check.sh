#!/bin/sh
# The checks of the agent. They need no machine, no model and no Home Assistant.
#
# They run lint, format, types and tests.
set -eu
cd "$(dirname "$0")"
uv sync --frozen --quiet
uv run --no-sync ruff check . ../image ../playground ../playground/agent/hagent-cli --config pyproject.toml
uv run --no-sync ruff format --check . ../image ../playground ../playground/agent/hagent-cli --config pyproject.toml
# A cold mypy run can take as long as the tests. Wait for both on failure.
uv run --no-sync mypy &
types=$!
status=0
uv run --no-sync pytest -c pyproject.toml -q -n 4 tests ../playground/tests || status=$?
wait "$types" || status=$?
exit "$status"
