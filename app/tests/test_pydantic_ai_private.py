"""The private parts of Pydantic AI that the app uses (TASK-77).

Pydantic AI can change a private name in any release. Each entry below
names the app file that depends on it. When a test here fails, read the
new Pydantic AI source and change that file. Then change the entry.

The app imports one private module: ``pydantic_ai.models._prompt_cache``
(``providers/breakpoints.py``). ``test_no_other_private_import`` parses
the app source with ``ast``. It fails when an import names another private
``pydantic_ai`` module in the module path, or a private name after
``import``. It does not check ``pydantic_ai_harness`` or a private name that
the app reads with ``getattr``. ``stream_request_id``
(``providers/chat.py``) reads the private field ``_response.source`` of a
streamed response with ``getattr``.
``test_streamed_failure_records_the_request_id`` in
``test_provider_request_id.py`` pins that read.
"""

from __future__ import annotations

import ast
import inspect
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
    (OpenRouterModel, "_process_streamed_response", "providers/breakpoints.py"),
    (OpenAIResponsesModel, "_process_provider_details", "providers/chat.py"),
    (OpenAIResponsesModel, "_process_streamed_response", "providers/chat.py"),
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
    """The app calls these with the arguments named here."""
    expected: list[tuple[type, str, list[str], str]] = [
        (
            OpenRouterModel,
            "_map_messages",
            ["self", "messages", "model_request_parameters", "model_settings"],
            "providers/breakpoints.py",
        ),
        (
            OpenRouterModel,
            "_add_cache_control_to_message",
            ["self", "message", "ttl"],
            "providers/breakpoints.py",
        ),
        (
            OpenRouterModel,
            "_limit_cache_points",
            ["self", "openai_messages", "has_tool_cache_point"],
            "providers/breakpoints.py",
        ),
        (
            OpenRouterModel,
            "_process_streamed_response",
            ["self", "response", "model_request_parameters", "model_settings"],
            "providers/breakpoints.py",
        ),
        (
            OpenAIResponsesModel,
            "_process_streamed_response",
            ["self", "response", "model_settings", "model_request_parameters"],
            "providers/chat.py",
        ),
    ]
    for cls, name, params, user in expected:
        found = list(inspect.signature(getattr(cls, name)).parameters)
        assert found[: len(params)] == params, (
            f"{cls.__name__}.{name} has new parameters {found}: check {user}"
        )


def _private_imports(tree: ast.Module) -> list[str]:
    """The private ``pydantic_ai`` modules and names that ``tree`` imports.

    A private module in the module path (``from pydantic_ai.models._x import
    y`` or ``import pydantic_ai._x``) gives the module. A private name after
    ``import`` (``from pydantic_ai.models import _x``) gives
    ``pydantic_ai.models._x``.
    """
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            paths = [alias.name for alias in node.names]
            names: list[str] = []
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            paths = [node.module]
            names = [alias.name for alias in node.names]
        else:
            continue
        for path in paths:
            root, *parts = path.split(".")
            if root != "pydantic_ai":
                continue
            if any(part.startswith("_") for part in parts):
                modules.append(path)
            else:
                modules += [f"{path}.{n}" for n in names if n.startswith("_")]
    return modules


def test_no_other_private_import() -> None:
    """A new private import must get an entry in this file."""
    found: dict[str, list[str]] = {}
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _private_imports(tree):
            found.setdefault(module, []).append(str(path.relative_to(SRC)))
    unlisted = {m: files for m, files in found.items() if m not in PRIVATE_IMPORTS}
    assert not unlisted, f"private Pydantic AI imports with no entry: {unlisted}"
    for module, (_names, user) in PRIVATE_IMPORTS.items():
        assert found.get(module) == [user], (module, found.get(module))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from pydantic_ai.models._x import y", ["pydantic_ai.models._x"]),
        ("import pydantic_ai._x.y", ["pydantic_ai._x.y"]),
        ("from pydantic_ai.models import a, _x", ["pydantic_ai.models._x"]),
        ("from pydantic_ai import (\n    a,\n    _x,\n)", ["pydantic_ai._x"]),
        ("def f():\n    from pydantic_ai import _x", ["pydantic_ai._x"]),
        ("from pydantic_ai.models import a", []),
        ("from pydantic_ai_harness import _x", []),
    ],
)
def test_the_import_scan_finds_private_imports(
    source: str, expected: list[str]
) -> None:
    assert _private_imports(ast.parse(source)) == expected
