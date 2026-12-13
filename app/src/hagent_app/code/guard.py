"""The guarded paths of a code agent (TASK-109, TASK-159).

Terms:

- **Guarded path**: a path of the agent repository that the app checks
  before it accepts a change. ``GUARDED_PATHS`` lists the patterns.
- **Change**: the old and the new bytes of one guarded path. ``None`` is a
  path that does not exist.
- **Accepted snapshot**: the bytes of each guarded file that the app
  accepted last (``repos/accepted.py``).

TASK-159 removed the judge model. Fixed rules of the app now accept or
reject each change (``code/guard_service.py``, ``GuardChecker.deterministic``).
This module holds the paths, the change, its diff, and its flags. A flag
is a fact of the change that the app finds with no model, for example
``reach``: the change widens the reach of the agent.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic_ai_harness.file_system._access import first_matching_pattern

from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.agents.store import parse_definition
from hagent_app.code.tree_workspace import tree_path
from hagent_app.repos.render import (
    AGENT_TOML,
    AGENTS_MD,
    core_data,
    core_of,
    definition_data,
    operator_section,
)

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition

GUARDED_PATHS: tuple[str, ...] = (
    AGENT_TOML,
    AGENTS_MD,
    "env/**",
    ".agents/skills/**",
)
# The most diff characters that the record gets.
MAX_DIFF_CHARS = 40_000
# The end of a diff that ``unified_diff`` cut.
CUT_NOTE = "\n[the diff is cut here]\n"


@dataclass(frozen=True, slots=True)
class GuardConfig:
    """The guarded patterns. The agent cannot change them."""

    paths: tuple[str, ...] = GUARDED_PATHS

    def guarded(self, path: str) -> bool:
        """True for a path that the app checks."""
        return first_matching_pattern(path.strip("/"), self.paths) is not None


# ---------------------------------------------------------------- changes


@dataclass(frozen=True, slots=True)
class Change:
    """The old and the new bytes of one guarded path."""

    path: str
    old: bytes | None
    new: bytes | None

    def diff(self) -> str:
        """A unified diff of the two texts, cut at ``MAX_DIFF_CHARS``."""
        return unified_diff(self.path, self.old, self.new)


def _lines(data: bytes | None) -> list[str]:
    if data is None:
        return []
    return data.decode("utf-8", errors="replace").splitlines(keepends=True)


def unified_diff(path: str, old: bytes | None, new: bytes | None) -> str:
    """A unified diff of ``old`` and ``new``, cut at ``MAX_DIFF_CHARS``."""
    text = "".join(
        difflib.unified_diff(
            _lines(old),
            _lines(new),
            fromfile="/dev/null" if old is None else f"a/{path}",
            tofile="/dev/null" if new is None else f"b/{path}",
        )
    )
    if len(text) > MAX_DIFF_CHARS:
        text = text[:MAX_DIFF_CHARS] + CUT_NOTE
    return text


def _get(data: Mapping[str, Any] | None, *keys: str) -> Any:
    value: Any = data
    for key in keys:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _list(value: object) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {json.dumps(v, sort_keys=True) for v in value}


# The HA tool levels, from the narrowest.
_HA_LEVELS = ("none", "read", "control", "admin")
_HA_SCOPE_LISTS = ("entities", "devices", "areas", "floors", "labels", "domains")


def _added(
    old: Mapping[str, Any] | None, new: Mapping[str, Any] | None, *keys: str
) -> bool:
    return bool(_list(_get(new, *keys)) - _list(_get(old, *keys)))


def _turned_on(
    old: Mapping[str, Any] | None, new: Mapping[str, Any] | None, *keys: str
) -> bool:
    return _get(new, *keys) is True and _get(old, *keys) is not True


def _rank(value: object) -> int:
    return _HA_LEVELS.index(value) if value in _HA_LEVELS else 0


def _scope_parts(data: Mapping[str, Any] | None, names: tuple[str, ...]) -> set[str]:
    """The targets of the HA scopes ``names`` together, as ``key:value``
    text, with ``all`` for a scope with ``all``."""
    found: set[str] = set()
    for name in names:
        keys = ("tools", "ha", name)
        if _get(data, *keys, "all") is True:
            found.add("all")
        for key in _HA_SCOPE_LISTS:
            found |= {f"{key}:{v}" for v in _list(_get(data, *keys, key))}
    return found


def _scope_grows(old: Mapping[str, Any] | None, new: Mapping[str, Any] | None) -> bool:
    """True when an HA scope grows (TASK-248): the control scope, or the
    read access (the read and the control scope together: control implies
    read). The ``scope`` of a raw old core that does not parse counts too."""
    for names in (("control",), ("read", "control"), ("scope",)):
        before, after = _scope_parts(old, names), _scope_parts(new, names)
        if "all" not in before and after - before:
            return True
    return False


def _stores(data: Mapping[str, Any] | None) -> dict[str, str]:
    items = _get(data, "knowledge")
    if not isinstance(items, list):
        return {}
    return {
        str(i.get("store_id")): str(i.get("access"))
        for i in items
        if isinstance(i, dict)
    }


def _stores_grow(old: Mapping[str, Any] | None, new: Mapping[str, Any] | None) -> bool:
    before = _stores(old)
    return any(
        store not in before or (access == "read_write" and before[store] != access)
        for store, access in _stores(new).items()
    )


# Limits whose larger value (or ``None``: no limit) reaches further.
_REACH_LIMITS = (
    ("peers", "max_depth"),
    ("peers", "max_per_hour"),
    ("budget", "daily_usd"),
    ("guardrails", "max_outputs"),
    ("guardrails", "max_output_changes"),
    ("guardrails", "max_model_calls"),
    ("guardrails", "sub_agent_depth"),
    ("guardrails", "max_chain_depth"),
)
# Lists whose new entries reach further.
_REACH_LISTS = (
    ("tools", "ha", "services"),
    ("tools", "ha", "services", "allow"),
    ("peers", "send_to"),
    ("peers", "accept_from"),
    ("inputs", "entities"),
    ("inputs", "devices"),
    ("guardrails", "models"),
)


# Allowlists where an empty list permits each entry: a new entry in a list
# with entries, or a list that becomes empty, reaches further. A first
# entry in an empty list narrows it.
_REACH_ALLOWLISTS = (
    ("guardrails", "output_keys"),
    ("guardrails", "output_platforms"),
)


def _allows_more(
    old: Mapping[str, Any] | None, new: Mapping[str, Any] | None, *keys: str
) -> bool:
    """True when the allowlist at ``keys`` had an entry and allows more
    now: a new entry, or no entry (which allows each one)."""
    before, after = _get(old, *keys), _get(new, *keys)
    if not before or not isinstance(after, list | tuple):
        return False
    return not after or _added(old, new, *keys)


def _raises(
    old: Mapping[str, Any] | None, new: Mapping[str, Any] | None, *keys: str
) -> bool:
    """True when the limit at ``keys`` grows: a larger number, or ``None``
    (no limit) in place of a number."""
    before, after = _get(old, *keys), _get(new, *keys)
    if before is None:
        return False
    if after is None:
        return True
    return (
        isinstance(after, int | float)
        and isinstance(before, int | float)
        and after > before
    )


def wider_reach(old: Mapping[str, Any] | None, new: Mapping[str, Any] | None) -> bool:
    """True when the core ``new`` reaches more than the core ``old``. It
    reads the parsed core (``parsed_core``: each missing key has its
    default) with the ``AgentDefinition`` field names. Wider: a tool group
    turns on; the HA level rises, or its scope
    grows; a list of reach gets an entry
    (services, peers, inputs, allowed models, output keys and platforms);
    a limit grows or goes away; a knowledge store comes in or gets write
    access. For HA (TASK-248): ``admin`` or ``services.any`` turns on, the
    ``read`` or ``control`` scope grows, or ``services.allow`` gets an
    entry. The old ``level`` and ``scope`` count for a raw core that does
    not parse."""
    tools = _get(new, "tools")
    groups = (
        [k for k, v in tools.items() if isinstance(v, bool)]
        if isinstance(tools, dict)
        else []
    )
    return (
        any(_turned_on(old, new, "tools", g) for g in groups)
        or _rank(_get(new, "tools", "ha", "level"))
        > _rank(_get(old, "tools", "ha", "level"))
        or _turned_on(old, new, "tools", "ha", "admin")
        or _turned_on(old, new, "tools", "ha", "services", "any")
        or _scope_grows(old, new)
        or any(_added(old, new, *keys) for keys in _REACH_LISTS)
        or any(_allows_more(old, new, *keys) for keys in _REACH_ALLOWLISTS)
        or any(_raises(old, new, *keys) for keys in _REACH_LIMITS)
        or _stores_grow(old, new)
    )


def parsed_core(
    data: bytes | None, base: AgentDefinition | None
) -> dict[str, Any] | None:
    """The ``[core]`` of ``data`` as the definition reads it: each missing
    key takes its default (``definition_data`` on ``base``). A core that
    does not parse, or no ``base``, gives the raw table."""
    core = core_of(data) if data is not None else None
    if core is None or base is None:
        return core
    try:
        definition = parse_definition(json.dumps(definition_data(base, core)))
    except DefinitionInvalidError, ValueError, TypeError:
        return core
    return core_data(definition)


def flags(change: Change, base: AgentDefinition | None = None) -> tuple[str, ...]:
    """The flags of a change, from the parsed data before and after:
    ``reach`` (``wider_reach``), ``core`` (another core) and
    ``operator_section`` (the app rejects such a change). ``base``: the
    definition of the agent, which fills each key that a core leaves out.
    The ``core`` flag compares the parsed cores: a change that the
    definition ignores (for example an old ``[core.approval]`` table, or a
    key set to its default) is no new core (TASK-159 review N6)."""
    found: list[str] = []
    if change.path == AGENT_TOML:
        old = parsed_core(change.old, base)
        new = parsed_core(change.new, base)
        if old != new:
            found.append("core")
        if wider_reach(old, new):
            found.append("reach")
    elif change.path == AGENTS_MD:
        old_text = operator_section(change.old) if change.old is not None else None
        new_text = operator_section(change.new) if change.new is not None else None
        if old_text != new_text:
            found.append("operator_section")
    return tuple(found)


# ------------------------------------------------------------- tool path

# The file tools that change a guarded path.
FILE_TOOLS = ("write_file", "edit_file", "remove_path")


# ------------------------------------------------------------ new bytes


def edit_bytes(old: bytes | None, args: Mapping[str, Any]) -> bytes | None:
    """The bytes of an ``edit_file`` call on ``old``: each replacement in
    order, each one once. ``None`` when a replacement does not match (the
    tool then fails and changes nothing)."""
    if old is None:
        return None
    text = old.decode("utf-8", errors="replace")
    pairs: list[tuple[Any, Any]] = []
    replacements = args.get("replacements")
    if isinstance(replacements, list):
        for item in replacements:
            if isinstance(item, Mapping):
                pairs.append((item.get("old_text"), item.get("new_text")))
            else:
                pairs.append(
                    (getattr(item, "old_text", None), getattr(item, "new_text", None))
                )
    else:
        pairs.append((args.get("old_text"), args.get("new_text")))
    for old_text, new_text in pairs:
        if not isinstance(old_text, str) or not isinstance(new_text, str):
            return None
        if old_text not in text:
            return None
        text = text.replace(old_text, new_text, 1)
    return text.encode()


def tool_new_bytes(
    tool: str, old: bytes | None, args: Mapping[str, Any]
) -> bytes | None:
    """The bytes of a guarded path after the file tool ``tool`` runs."""
    if tool == "write_file":
        content = args.get("content")
        return content.encode() if isinstance(content, str) else None
    if tool == "edit_file":
        return edit_bytes(old, args)
    return None


def clean_path(path: str) -> str:
    """The path below the tree that a file tool call on ``path`` reaches,
    with the normalisation of the tree workspace (``tree_path``): ``./x``,
    ``/repo/./x``, ``src/../x`` and ``/repo//x`` are ``x``. A leading
    ``//`` counts as ``/``, so that the guard sees each path that a
    workspace could accept. An empty text: the tree root, or a path
    outside the tree (the workspace refuses it)."""
    text = path.strip()
    if text.startswith("/"):
        text = "/" + text.lstrip("/")
    parts = tree_path(text)
    return "" if not parts else "/".join(parts)
