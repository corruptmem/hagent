"""The texts and the numbers that the agent programs share with the app."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from hagent_app.machine import ha_api
from hagent_app.machine.ports import REMOVED_MODES
from hagent_app.machine.problems import REFUSED
from test_machine_channel_index import _routes

AGENT = Path(__file__).parents[1] / "machine-agent/src/hagent_agent"
INSTRUCTIONS = AGENT / "instructions.md"
# The addresses that start a path in the instructions.
_CHANNEL = r"(?:http://127\.0\.0\.1:3180|http://hagent)"


def test_the_default_agent_knows_the_errors_of_the_channel() -> None:
    """``test_machine_responses.py`` proves that the app sends these texts."""
    source = (AGENT / "models.py").read_text()
    assert 'BUDGET_SPENT = "daily budget of "' in source
    assert 'KEY_REFUSED = "the provider refused the key "' in source
    assert f"REFUSED = frozenset({{{', '.join(map(str, sorted(REFUSED)))}}})" in source


def _paths(text: str) -> Iterator[str]:
    """Each channel path in the instructions: after the address of the
    channel, after an HTTP method, and in a call of an HTTP client."""
    yield from re.findall(_CHANNEL + r"(/[\w/<>.-]*)", text)
    yield from re.findall(r"\b(?:GET|POST|PUT|PATCH|DELETE) (/[\w/<>.-]*)", text)
    yield from re.findall(r"\.(?:get|post|put|patch|delete)\(\"(/[\w/<>.-]*)", text)


async def test_the_instructions_name_only_routes_that_exist() -> None:
    text = INSTRUCTIONS.read_text()
    found = {p.rstrip("/.") for p in _paths(text)}
    assert "/self" in found
    assert set(_paths('http.get("/ha/api/states").json()')) == {"/ha/api/states"}
    patterns = [
        re.compile(re.sub(r"<\w+>", "[^/]+", r["path"].rstrip("/")) + "$")
        for r in await _routes()
    ]
    unknown = [p for p in found if not any(x.match(p) for x in patterns)]
    assert unknown == []
    for gone in ("AG-UI", "uvicorn"):
        assert gone not in text


@pytest.mark.parametrize("mode", sorted(REMOVED_MODES))
def test_the_instructions_name_only_port_modes_that_exist(mode: str) -> None:
    text = INSTRUCTIONS.read_text()
    assert f"`{mode}`" not in text
    assert f'"mode": "{mode}"' not in text


def test_the_statistics_limit_is_under_the_runner_wait() -> None:
    # The runner waits STATISTICS_TIMEOUT for the answer. The channel must
    # give up first, so that the machine gets the error of the channel.
    source = (
        Path(__file__).parents[1] / "machine-agent/src/hagent_runner/transport.py"
    ).read_text()
    tree = ast.parse(source)
    [wait] = [
        node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and [getattr(t, "id", None) for t in node.targets] == ["STATISTICS_TIMEOUT"]
        and isinstance(node.value, ast.Constant)
    ]
    assert isinstance(wait, float)
    assert wait >= ha_api.STATISTICS_LIMIT + 10
