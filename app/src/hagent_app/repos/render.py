"""The files that the app writes into an agent repository.

Two groups:

- **Layout files**: the first content of a new repository
  (design-code-first 5.2). The agent owns them after the first commit.
- **Rendered parts** (TASK-109): the app renders the agent definition into
  two files of the agent. The core is the ``[core]`` table of
  ``agent.toml``, between the core markers. The operator instructions are
  the operator section of ``AGENTS.md``, between the operator markers. The
  app rewrites only the bytes between the markers. The rest of each file
  belongs to the agent.
- **Protected files**: ``env/pyproject.toml`` and ``env/uv.lock`` come from
  the approved environment files in the database (``hagent_app.envs``).

Each rendering is deterministic: the same definition gives the same bytes.
The sync compares bytes, so this matters.
"""

from __future__ import annotations

import copy
import json
import math
import re
import tomllib
from collections.abc import Mapping
from typing import Any

from hagent_app.agents.definition import AgentDefinition
from hagent_app.envs.files import EnvFiles

AGENT_TOML = "agent.toml"
AGENTS_MD = "AGENTS.md"
PYPROJECT = "env/pyproject.toml"
LOCK = "env/uv.lock"
# The environment files that the app writes from the approved files.
ENV_PATHS = (PYPROJECT, LOCK)
# The files of the old layout (before TASK-109). The sync removes them.
OLD_CORE = "core.toml"
OLD_OPERATOR = "OPERATOR.md"
OLD_PATHS = (OLD_CORE, OLD_OPERATOR)
# The table of agent.toml that holds the core.
CORE_KEY = "core"
# The [judge] table of agent.toml (TASK-109). TASK-159 removed the judge; the
# app ignores the table of an older agent.toml.
JUDGE_KEY = "judge"

# Definition fields that hold free JSON. TOML has no null, so the core
# holds each of them as JSON text.
JSON_FIELDS = (("result", "schema"), ("on_failure", "value"))
# Definition fields that are not in the core: the app keeps the first
# AGENTS.md text, and the operator section of AGENTS.md holds the operator
# instructions. The run mode (``live`` or ``shadow``) is an operator record
# of the app database only (TASK-147): no file of the agent repository
# holds it, so the agent cannot read it. The switch of the trajectory judge
# (TASK-242) is also an operator record: the agent cannot change it.
NOT_IN_CORE = (
    "kind",
    "mode",
    "instructions",
    "operator_instructions",
    "trajectory_judge",
)
# The keys of an old ``[core]`` that the parse ignores. ``capabilities``
# (removed by TASK-82.1) held the old flag ``trajectory_judge``: the switch
# of the trajectory judge must not follow a file of the agent (TASK-242).
IGNORED_IN_CORE = ("capabilities",)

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
    """The data of the core: the definition without the instruction texts
    and the kind, with each free JSON field as JSON text."""
    data = definition.to_data()
    for name in NOT_IN_CORE:
        data.pop(name, None)
    for section, field in JSON_FIELDS:
        # A kind can leave a section out (TASK-82.2: on_failure).
        part = data.get(section)
        if not isinstance(part, dict):
            continue
        value = part.get(field)
        if value is not None:
            part[field] = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return data


def definition_data(
    definition: AgentDefinition, core: Mapping[str, Any]
) -> dict[str, Any]:
    """The definition data of a parsed ``[core]`` table: the free JSON
    fields parsed, the ignored keys (``IGNORED_IN_CORE``) dropped, and the
    fields that are not in the core taken from ``definition``. A key that
    is not in the table has no value (null). The caller validates the
    result (``agents.store.parse_definition``). Raise ``ValueError`` for a
    JSON field that is not JSON text."""
    data = copy.deepcopy(dict(core))
    for name in IGNORED_IN_CORE:
        data.pop(name, None)
    for section, field in JSON_FIELDS:
        part = data.get(section)
        if isinstance(part, dict) and isinstance(part.get(field), str):
            part[field] = json.loads(part[field])
    current = definition.to_data()
    for name in NOT_IN_CORE:
        if name in current:
            data[name] = current[name]
        else:
            # A kind can leave a field out (TASK-242: trajectory_judge).
            data.pop(name, None)
    return data


# The marker lines of the core in agent.toml, and of the operator section
# in AGENTS.md. The app finds each part by its markers.
CORE_BEGIN = "# >>> hagent core: the operator settings of this agent. Keep this line."
CORE_END = "# <<< hagent core. Keep this line."
_CORE_NOTE = """\
# The core: scope, models, schedules and budgets. The app writes this table
# from the agent definition. A field that is not here has no value (null).
# result.schema and on_failure.value hold JSON text.
"""
OPERATOR_BEGIN = (
    "<!-- >>> hagent operator section: the instructions of the operator. They "
    "win over each other instruction. Keep this line. -->"
)
OPERATOR_END = "<!-- <<< hagent operator section. Keep this line. -->"


class SpliceError(ValueError):
    """The app cannot put a rendered part into the file."""


def core_block(definition: AgentDefinition) -> str:
    """The core of ``definition`` as the text between the core markers,
    with the markers."""
    body = toml_document({CORE_KEY: core_data(definition)})
    head, _, rest = body.partition("\n")
    return f"{CORE_BEGIN}\n{head}\n{_CORE_NOTE}{rest}{CORE_END}\n"


def _header(line: str) -> str | None:
    """The table name of a table header line, or ``None``."""
    text = line.strip()
    if not text.startswith("["):
        return None
    text = text.removeprefix("[[").removeprefix("[")
    name = text.split("]", 1)[0].strip()
    return name or None


def _core_name(name: str) -> bool:
    first = name.split(".", 1)[0].strip().strip('"').strip("'")
    return first == CORE_KEY


def _without_core(text: str) -> str:
    """``text`` without the core: each marker line, and each table of the
    core up to the end marker or the next table that is not in the core."""
    out: list[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if bare in {CORE_BEGIN, CORE_END}:
            inside = False
            continue
        name = _header(bare)
        if name is not None:
            inside = _core_name(name)
        if not inside:
            out.append(line)
    return "".join(out)


def _loads(text: str) -> dict[str, Any] | None:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError, ValueError, RecursionError:
        return None


def with_core(data: bytes, definition: AgentDefinition) -> bytes:
    """``agent.toml`` with the core of ``definition``. The core goes to the
    end of the file, so that no key of the agent falls into a core table.
    The other lines keep their bytes. Raise ``SpliceError`` when the result
    is not valid TOML, or when it changes a value of the agent."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as err:
        msg = "agent.toml is not UTF-8"
        raise SpliceError(msg) from err
    rest = _without_core(text).rstrip()
    block = core_block(definition)
    result = f"{rest}\n\n{block}" if rest else block
    parsed = _loads(result)
    if parsed is None:
        msg = "agent.toml with the core is not valid TOML"
        raise SpliceError(msg)
    before = _loads(text)
    if before is not None:
        before.pop(CORE_KEY, None)
        mine = {k: v for k, v in parsed.items() if k != CORE_KEY}
        if mine != before:
            msg = "the core cannot go into agent.toml without a change of other values"
            raise SpliceError(msg)
    if parsed.get(CORE_KEY) != tomllib.loads(block).get(CORE_KEY):
        msg = "agent.toml holds the core more than once"
        raise SpliceError(msg)
    return result.encode()


def core_of(data: bytes) -> dict[str, Any] | None:
    """The ``[core]`` table of ``agent.toml``, or ``None`` when the file is
    not valid TOML or has no core table."""
    try:
        parsed = _loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        return None
    core = None if parsed is None else parsed.get(CORE_KEY)
    return core if isinstance(core, dict) else None


def operator_section(data: bytes) -> str | None:
    """The operator instructions in the operator section of ``AGENTS.md``:
    the text between the line after the begin marker and the line break
    before the end marker. ``None`` when the file is not UTF-8, or does not
    hold each marker once, in order."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    begin = f"{OPERATOR_BEGIN}\n"
    end = f"\n{OPERATOR_END}"
    if text.count(OPERATOR_BEGIN) != 1 or text.count(OPERATOR_END) != 1:
        return None
    start = text.find(begin)
    stop = text.find(end, start + len(begin) - 1) if start >= 0 else -1
    if start < 0 or stop < 0:
        return None
    if start > 0 and text[start - 1] != "\n":
        return None
    after = stop + len(end)
    if after < len(text) and text[after] != "\n":
        return None
    return text[start + len(begin) : stop] if stop >= start + len(begin) else ""


def operator_block(text: str | None) -> str:
    """The operator section of ``text``, with the markers. The section of
    no instructions is empty."""
    return f"{OPERATOR_BEGIN}\n{text or ''}\n{OPERATOR_END}\n"


def with_operator(data: bytes, text: str | None) -> bytes:
    """``AGENTS.md`` with the operator section of ``text`` at the start.
    A valid section is replaced where it is. Without a valid section, the
    app removes each marker line and puts the new section first."""
    try:
        current = data.decode("utf-8")
    except UnicodeDecodeError:
        current = data.decode("utf-8", errors="replace")
    block = operator_block(text)
    if operator_section(data) is not None:
        start = current.find(f"{OPERATOR_BEGIN}\n")
        stop = current.find(f"\n{OPERATOR_END}", start) + len(f"\n{OPERATOR_END}")
        if stop < len(current) and current[stop] == "\n":
            stop += 1
        return (current[:start] + block + current[stop:]).encode()
    lines = [
        line
        for line in current.splitlines(keepends=True)
        if OPERATOR_BEGIN not in line and OPERATOR_END not in line
    ]
    rest = "".join(lines).lstrip("\n")
    return (block + ("\n" + rest if rest else "")).encode()


# ---------------------------------------------------------------- layout

_AGENT_TOML = b'''\
# agent.toml: the declarations of this agent (design-code-first 6).
# The agent owns this file. The app reads it at each reload point.
entry = "agent:handle"
# The entry function gets the typed hagent.Invocation.
invocation = "typed"

# Triggers. type: time (cron, every_seconds or at) or event (entities or
# event_type). deliver: code (handle() runs, the default) or conversation
# (a turn of your model; handle() does not run). instructions go with the
# message of each fire.
#
# The wake trigger: a regular turn to check and improve the code. Change
# its time or its instructions, or delete it.
[[triggers]]
id = "wake"
type = "time"
every_seconds = 86400         # or cron = "0 5 * * *"
deliver = "conversation"
instructions = """\\
This is your regular wake-up turn. Check that your code still serves the \\
operator instructions: read your recent invocations, errors, warnings and \\
outputs. Fix the causes of problems, improve the code where the evidence \\
supports it, test it and commit it. Keep your notes in knowledge/ up to \\
date. End with a short report of what you checked and what you changed."""

# [[triggers]]
# id = "rooms"
# type = "event"
# entities = ["sensor.room_a_temperature"]
# debounce_seconds = 30
#
# [[triggers]]
# id = "tick"
# type = "time"
# every_seconds = 300         # or cron = "*/5 * * * *"
# data = { purpose = "control step" }
#
# [outputs.flow_target]
# platform = "sensor"
# name = "Flow target"
# unit = "\xc2\xb0C"
# device_class = "temperature"
'''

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
# TASK-159 removed ``requests/`` (the change requests). An old repository
# keeps the folder; the app no longer reads it.
_EMPTY_FOLDERS = ("knowledge", "state", "workspace", ".agents/skills")

# The excludes of the app (design-code-first 5.2). They go into the
# information file of the git directory, so the agent cannot remove them.
GIT_EXCLUDES = b"""\
__pycache__/
*.pyc
/state/tmp/
/workspace/tmp/
"""


def protected_files(env: EnvFiles) -> dict[str, bytes]:
    """The approved content of each protected file. ``env`` holds the
    approved environment files of the agent."""
    return {PYPROJECT: env.pyproject, LOCK: env.lock}


def layout_files(definition: AgentDefinition, env: EnvFiles) -> dict[str, bytes]:
    """Every file of a new repository, with the protected files."""
    instructions = definition.instructions
    if not instructions.endswith("\n"):
        instructions += "\n"
    files = {
        AGENTS_MD: with_operator(
            instructions.encode(), definition.operator_instructions
        ),
        AGENT_TOML: with_core(_AGENT_TOML, definition),
        "src/agent/__init__.py": _ENTRY,
        "tests/test_agent.py": _TEST,
        ".gitignore": _GITIGNORE,
    }
    files |= {f"{folder}/.gitkeep": b"" for folder in _EMPTY_FOLDERS}
    files |= protected_files(env)
    return files
