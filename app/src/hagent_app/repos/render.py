"""The files that the app writes into an agent repository.

Two groups:

- **Layout files**: the first content of a new repository
  (design-code-first 5.2). The agent owns them after the first commit, and
  the app never writes them again.
- **Protected files**: the renderings of the approved settings
  (design-code-first 7.2). ``core.toml`` and ``OPERATOR.md`` come from the
  current agent definition. ``env/pyproject.toml`` and ``env/uv.lock`` come
  from the approved environment files in the database (``hagent_app.envs``).

Each rendering is deterministic: the same definition gives the same bytes.
The protected-file check compares bytes, so this matters.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any

from hagent_app.agents.definition import AgentDefinition
from hagent_app.envs.files import EnvFiles

CORE = "core.toml"
OPERATOR_FILE = "OPERATOR.md"
PYPROJECT = "env/pyproject.toml"
LOCK = "env/uv.lock"
PROTECTED_PATHS = (CORE, OPERATOR_FILE, PYPROJECT, LOCK)

# Definition fields that hold free JSON. TOML has no null, so core.toml
# holds each of them as JSON text.
_JSON_FIELDS = (("result", "schema"), ("on_failure", "value"))
# Definition fields that are not in core.toml: AGENTS.md and OPERATOR.md
# hold them.
_NOT_IN_CORE = ("instructions", "operator_instructions")

_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}

# ------------------------------------------------------------------ TOML


def _string(value: str) -> str:
    out = ['"']
    for char in value:
        code = ord(char)
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif code < 0x20 or code == 0x7F:  # noqa: PLR2004 - control characters
            out.append(f"\\u{code:04X}")
        elif 0xD800 <= code <= 0xDFFF:  # noqa: PLR2004 - a lone surrogate
            out.append("\\uFFFD")
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def _key(key: str) -> str:
    return key if _BARE_KEY.fullmatch(key) else _string(key)


def _value(value: Any) -> str:  # noqa: PLR0911 - one return for each TOML type
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, list | tuple):
        if any(item is None for item in value):
            msg = "TOML has no null: an array cannot hold null"
            raise ValueError(msg)
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, Mapping):
        items = [f"{_key(k)} = {_value(v)}" for k, v in value.items() if v is not None]
        return "{" + ", ".join(items) + "}"
    msg = f"no TOML form for {type(value).__name__}"
    raise TypeError(msg)


def toml_document(data: Mapping[str, Any]) -> str:
    """``data`` as a TOML document. A key with the value ``None`` is left out.

    A nested object becomes a table. A list becomes an array, and an object
    in a list becomes an inline table.
    """
    lines: list[str] = []

    def table(path: list[str], body: Mapping[str, Any]) -> None:
        scalars = [
            (k, v)
            for k, v in body.items()
            if v is not None and not isinstance(v, Mapping)
        ]
        tables = [(k, v) for k, v in body.items() if isinstance(v, Mapping)]
        if path and (scalars or not tables):
            if lines:
                lines.append("")
            lines.append("[" + ".".join(_key(p) for p in path) + "]")
        lines.extend(f"{_key(k)} = {_value(v)}" for k, v in scalars)
        for key, child in tables:
            table([*path, key], child)

    table([], data)
    return "\n".join(lines) + "\n"


def core_data(definition: AgentDefinition) -> dict[str, Any]:
    """The data of ``core.toml``: the definition without the instruction
    texts, with each free JSON field as JSON text."""
    data = definition.to_data()
    for name in _NOT_IN_CORE:
        data.pop(name, None)
    for section, field in _JSON_FIELDS:
        value = data[section].get(field)
        if value is not None:
            data[section][field] = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return data


_CORE_HEADER = """\
# core.toml: the operator settings of this agent (design-code-first 7).
#
# hagent writes this file from the approved agent definition. The agent
# cannot change it: the app writes the approved content back. To ask for a
# change, write requests/core.toml. A field that is not here has no value
# (null). result.schema and on_failure.value hold JSON text.

"""


def core_toml(definition: AgentDefinition) -> bytes:
    """The content of ``core.toml``."""
    return (_CORE_HEADER + toml_document(core_data(definition))).encode()


_OPERATOR_HEADER = """\
<!--
OPERATOR.md: the instructions of the operator. The agent must follow them.
hagent writes this file from the agent definition. The agent cannot change
it. To ask for a change, write requests/OPERATOR.md.
-->

"""


def operator_md(definition: AgentDefinition) -> bytes:
    """The content of ``OPERATOR.md``."""
    text = definition.operator_instructions
    body = text if text is not None else "The operator gave no instructions."
    if not body.endswith("\n"):
        body += "\n"
    return (_OPERATOR_HEADER + body).encode()


def protected_files(definition: AgentDefinition, env: EnvFiles) -> dict[str, bytes]:
    """The approved content of each protected file. ``env`` holds the
    approved environment files of the agent."""
    return {
        CORE: core_toml(definition),
        OPERATOR_FILE: operator_md(definition),
        PYPROJECT: env.pyproject,
        LOCK: env.lock,
    }


# ---------------------------------------------------------------- layout

_AGENT_TOML = b"""\
# agent.toml: the declarations of this agent (design-code-first 6).
# The agent owns this file. The app reads it at each reload point.
entry = "agent:handle"
# The entry function gets the typed hagent.Invocation.
invocation = "typed"

# [wake]
# cron = "0 5 * * *"          # own conversation schedule; default: each 24 h
#
# [[subscriptions]]
# id = "rooms"
# kind = "state"              # state | event
# entities = ["sensor.room_a_temperature"]
# debounce_seconds = 30
#
# [[schedules]]
# id = "tick"
# every_seconds = 300         # or cron = "*/5 * * * *"
# data = { purpose = "control step" }
#
# [outputs.flow_target]
# platform = "sensor"
# name = "Flow target"
# unit = "\xc2\xb0C"
# device_class = "temperature"
"""

_ENTRY = b'''\
"""The entry function of this agent.

The app calls ``handle`` for each invocation. Write the logic of the agent
here, or in other modules of ``src/``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hagent import Invocation, Result


def handle(invocation: Invocation) -> Result:
    """Answer one invocation."""
    raise NotImplementedError("the agent has no logic yet")
'''

_TEST = b'''\
"""One test that shows the test layout. Replace it with real tests."""

import pytest

from agent import handle


def test_handle_is_not_implemented() -> None:
    with pytest.raises(NotImplementedError):
        handle(None)
'''

_GITIGNORE = b"""\
workspace/tmp/
__pycache__/
*.pyc
.pytest_cache/
.ruff_cache/
.mypy_cache/
"""

# The folders of the layout that hold no file at the start. Git keeps no
# empty folder, so each gets an empty .gitkeep file.
_EMPTY_FOLDERS = ("knowledge", "state", "workspace", ".agents/skills", "requests")

# The excludes of the app (design-code-first 5.2). They go into the
# information file of the git directory, so the agent cannot remove them.
GIT_EXCLUDES = b"""\
__pycache__/
*.pyc
/state/tmp/
/workspace/tmp/
"""


def layout_files(definition: AgentDefinition, env: EnvFiles) -> dict[str, bytes]:
    """Every file of a new repository, with the protected files."""
    instructions = definition.instructions
    if not instructions.endswith("\n"):
        instructions += "\n"
    files = {
        "AGENTS.md": instructions.encode(),
        "agent.toml": _AGENT_TOML,
        "src/agent/__init__.py": _ENTRY,
        "tests/test_agent.py": _TEST,
        ".gitignore": _GITIGNORE,
    }
    files |= {f"{folder}/.gitkeep": b"" for folder in _EMPTY_FOLDERS}
    files |= protected_files(definition, env)
    return files
