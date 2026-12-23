"""The private parts of Pydantic AI and of pydantic_ai_harness that the app
uses (TASK-77, TASK-89).

Pydantic AI and the harness can change a private name in any release. Each
entry below names the app file that depends on it. When a test here fails,
read the new source and change that file. Then change the entry.

The app imports the private modules in ``PRIVATE_IMPORTS``. A test reads the
import statements of the app source with ``ast``. It fails when an import
names a private module of ``pydantic_ai`` or ``pydantic_ai_harness`` that
has no entry, a private name after ``import``, or a name of a private
module that the entry does not list.

The reader does not check a private name that the app reads with
``getattr``. ``stream_request_id`` (``providers/chat.py``) reads the private
field ``_response.source`` of a streamed response with ``getattr``.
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

# The private imports of the app: module -> (names, the files that use them).
PRIVATE_IMPORTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "pydantic_ai.models._prompt_cache": (
        ("LOOKBACK_SAFE_BLOCKS",),
        ("providers/breakpoints.py",),
    ),
    "pydantic_ai.models.anthropic._request_params": (
        ("_MIN_TOKENS_AFTER_THINKING_BUDGET", "default_max_tokens"),
        ("providers/anthropic_model.py",),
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


# The packages whose private parts the reader looks for.
PACKAGES = ("pydantic_ai", "pydantic_ai_harness")


def _ours(module: str) -> bool:
    """True for a module path of ``PACKAGES``."""
    return any(module == p or module.startswith(f"{p}.") for p in PACKAGES)


def _private(module: str) -> bool:
    """True for a module path of ``PACKAGES`` with a private part."""
    return _ours(module) and any(part.startswith("_") for part in module.split("."))


def private_import_names(source: str) -> list[tuple[str, str]]:
    """The private imports of ``source``: (module, name) pairs.

    It reads the import statements with ``ast`` (TASK-90: a regex here
    backtracked without end on a long import list). ``from <private module>
    import y`` gives ``(module, "y")``, and ``import <private module>`` gives
    ``(module, "*")``. A private name after ``import`` from a public module
    gives ``(<module>.<name>, "*")``: ``from pydantic_ai.models import _x``.
    """
    found: list[tuple[str, str]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [(a.name, "*") for a in node.names if _private(a.name)]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            module = node.module
            if not _ours(module):
                continue
            if _private(module):
                found += [(module, a.name) for a in node.names]
            else:
                found += [
                    (f"{module}.{a.name}", "*") for a in node.names if a.name[0] == "_"
                ]
    return found


def private_imports(source: str) -> list[str]:
    """The private modules that ``source`` imports, once each, in order."""
    return list(dict.fromkeys(m for m, _name in private_import_names(source)))


def test_the_import_reader_finds_private_imports() -> None:
    source = (
        "from pydantic_ai.models._prompt_cache import X\n"
        "import pydantic_ai._utils\n"
        "from pydantic_ai import (\n    Agent,\n    _private as p,\n)\n"
        "from pydantic_ai_harness._x import y, z\n"
        "from pydantic_ai_harness.shell import Shell\n"
        "from pydantic_ai_harness_other._x import y\n"
        "from pydantic_ai.messages import TextPart\n"
        "def f():\n    from pydantic_ai.models import _hidden\n"
    )
    assert private_imports(source) == [
        "pydantic_ai.models._prompt_cache",
        "pydantic_ai._utils",
        "pydantic_ai._private",
        "pydantic_ai_harness._x",
        "pydantic_ai.models._hidden",
    ]
    assert ("pydantic_ai_harness._x", "z") in private_import_names(source)


def test_the_import_reader_takes_a_long_import_list() -> None:
    """A long multi-line import list with no private name (TASK-90 review
    B1: the old regex did not finish on 16 names)."""
    names = ",\n".join(f"    Name{i} as alias{i}" for i in range(500))
    source = f"from pydantic_ai.messages import (\n{names},\n)\n"
    assert private_imports(source) == []
    assert private_imports(source + "from pydantic_ai import _late\n") == [
        "pydantic_ai._late"
    ]


def test_no_other_private_import() -> None:
    """A new private import must get an entry in this file."""
    names: dict[str, set[str]] = {}
    users: dict[str, set[str]] = {}
    for path in SRC.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if not any(package in source for package in PACKAGES):
            continue  # no import to find: skip the slow parse
        for module, name in private_import_names(source):
            names.setdefault(module, set()).add(name)
            users.setdefault(module, set()).add(str(path.relative_to(SRC)))
    unlisted = {m: sorted(f) for m, f in users.items() if m not in PRIVATE_IMPORTS}
    assert not unlisted, f"private imports with no entry: {unlisted}"
    for module, (listed, files) in PRIVATE_IMPORTS.items():
        assert names.get(module) == set(listed), (module, names.get(module))
        assert users.get(module) == set(files), (module, users.get(module))
