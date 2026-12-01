"""The private parts of Pydantic AI that the app uses (TASK-77).

Pydantic AI can change a private name in any release. Each entry below
names the app file that depends on it. When a test here fails, read the
new Pydantic AI source and change that file. Then change the entry.

The app imports one private module: ``pydantic_ai.models._prompt_cache``
(``providers/breakpoints.py``). It imports no other private module. The
last test checks that with the source of the app.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.models.openrouter import OpenRouterModel

SRC = Path(__file__).resolve().parents[1] / "src" / "hagent_app"

# The private imports of the app: module -> (names, the file that uses them).
PRIVATE_IMPORTS = {
    "pydantic_ai.models._prompt_cache": (
        ("LOOKBACK_SAFE_BLOCKS",),
        "providers/breakpoints.py",
    ),
}

# The private methods that the app overrides or calls:
# (class, method, the file that uses it).
PRIVATE_METHODS = [
    (OpenRouterModel, "_map_messages", "providers/breakpoints.py"),
    (OpenRouterModel, "_add_cache_control_to_message", "providers/breakpoints.py"),
    (OpenRouterModel, "_limit_cache_points", "providers/breakpoints.py"),
    (OpenAIResponsesModel, "_process_provider_details", "providers/chat.py"),
]


def test_private_prompt_cache_constant() -> None:
    from pydantic_ai.models._prompt_cache import LOOKBACK_SAFE_BLOCKS  # noqa: PLC0415

    # breakpoints.py keeps the cache breakpoint of a wide step on this value.
    assert LOOKBACK_SAFE_BLOCKS == 18, (
        "pydantic_ai.models._prompt_cache.LOOKBACK_SAFE_BLOCKS changed: "
        "check providers/breakpoints.py"
    )


@pytest.mark.parametrize(("cls", "name", "user"), PRIVATE_METHODS)
def test_private_method_exists(cls: type, name: str, user: str) -> None:
    method = getattr(cls, name, None)
    assert callable(method), (
        f"{cls.__name__}.{name} is gone from Pydantic AI: check {user}"
    )


def test_private_method_signatures() -> None:
    """breakpoints.py calls these with the arguments named here."""
    expected = {
        "_map_messages": [
            "self",
            "messages",
            "model_request_parameters",
            "model_settings",
        ],
        "_add_cache_control_to_message": ["self", "message", "ttl"],
        "_limit_cache_points": ["self", "openai_messages", "has_tool_cache_point"],
    }
    for name, params in expected.items():
        found = list(inspect.signature(getattr(OpenRouterModel, name)).parameters)
        assert found[: len(params)] == params, (
            f"OpenRouterModel.{name} has new parameters {found}: "
            "check providers/breakpoints.py"
        )


def test_no_other_private_import() -> None:
    """A new private import must get an entry in this file."""
    pattern = re.compile(
        r"^\s*(?:from|import)\s+(pydantic_ai(?:\.[A-Za-z]\w*)*\._\w+(?:\.\w+)*)",
        re.MULTILINE,
    )
    found: dict[str, list[str]] = {}
    for path in SRC.rglob("*.py"):
        for module in pattern.findall(path.read_text(encoding="utf-8")):
            found.setdefault(module, []).append(str(path.relative_to(SRC)))
    unlisted = {m: files for m, files in found.items() if m not in PRIVATE_IMPORTS}
    assert not unlisted, f"private Pydantic AI imports with no entry: {unlisted}"
    for module, (_names, user) in PRIVATE_IMPORTS.items():
        assert found.get(module) == [user], (module, found.get(module))
