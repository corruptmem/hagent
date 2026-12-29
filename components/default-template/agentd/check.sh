#!/bin/sh
# The checks of the agent. They need no machine, no model and no Home Assistant.
#
# They run lint, format, types and tests.
set -eu
cd "$(dirname "$0")"
uv sync --frozen --quiet
uv run --no-sync ruff check . ../image ../playground ../playground/agent/hagent-cli --config pyproject.toml
uv run --no-sync ruff format --check . ../image ../playground ../playground/agent/hagent-cli --config pyproject.toml
uv run --no-sync mypy
uv run --no-sync pytest -c pyproject.toml -q -n 4 tests ../playground/tests
