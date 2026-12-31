"""TASK-257 AC 3: hagent-cli has a command for each route of the channel.

``docs/hagent-cli.md`` is generated from the command table of the program,
and a test of the program proves that it is current. So this test needs no
Rust and no built program.
"""

from __future__ import annotations

import re
from pathlib import Path

from hagent_app.machine.channel_index import TEXTS

DOC = Path(__file__).resolve().parents[3] / "docs" / "hagent-cli.md"
# The routes that only the command ``api`` reaches, each with its reason.
ONLY_API = {
    # An OpenTelemetry exporter sends protobuf there, not a person.
    "POST /otel/v1/traces",
    "POST /otel/v1/metrics",
    "POST /otel/v1/logs",
    # `model ask` uses chat completions. This one is for an SDK.
    "POST /llm/openai/v1/responses",
    # It says only that the API runs.
    "GET /ha/api/",
    # git uses them: the origin of a repository.
    "GET /git/<name>.git/info/refs",
    "POST /git/<name>.git/git-upload-pack",
    "POST /git/<name>.git/git-receive-pack",
}


def _routes(text: str) -> dict[str, set[str]]:
    """Each command of the reference and its routes."""
    found: dict[str, set[str]] = {}
    for part in text.split("\n### hagent-cli ")[1:]:
        name, _, rest = part.partition("\n")
        (line,) = re.findall(
            r"^Route(?:s that only this command reaches)?: (.*)$", rest, re.MULTILINE
        )
        found[name] = set(re.findall(r"`([^`]+)`", line))
    return found


def _same(route: str) -> str:
    """The names of the path parameters do not matter."""
    return re.sub(r"<[^>]+>", "<>", route)


def test_each_route_has_a_command() -> None:
    commands = _routes(DOC.read_text())
    only_api = commands.pop("api")
    typed = {_same(r) for routes in commands.values() for r in routes}
    routes = {_same(r) for r in TEXTS}
    assert routes - typed == {_same(r) for r in ONLY_API}, (
        "add a command to components/hagent-cli"
    )
    assert typed - routes == set(), "a command has a route that is gone"
    assert only_api == ONLY_API
