"""The parsers of the change request files (design-code-first 7.3).

Terms:

- **Request file**: one of the files ``requests/core.toml``,
  ``requests/OPERATOR.md`` and ``requests/packages.toml`` of an agent
  repository. The agent writes it. The app reads it from the commit of
  ``main`` (``change_requests/service.py``), never from the live tree.
- **Merge patch**: the content of ``requests/core.toml``. Each key names a
  field of the core, in the form of ``core.toml``. A table merges into the
  table of the core. Another value replaces the value of the core. The
  empty table ``{}`` asks for the default value of the field. The key
  ``reason`` is the reason of the request, and it is not part of the patch.

The functions here are pure: they take text and return a parsed request,
or raise ``RequestInvalidError`` with the list of problems. An error text
never holds the text of the request file.
"""

from __future__ import annotations

import copy
import json
import re
import tomllib
from dataclasses import dataclass
from typing import Any

from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.agents.store import parse_definition
from hagent_app.envs.files import normalize
from hagent_app.repos.render import JSON_FIELDS, NOT_IN_CORE

CORE_PATH = "requests/core.toml"
OPERATOR_PATH = "requests/OPERATOR.md"
PACKAGES_PATH = "requests/packages.toml"
DECISIONS_DIR = "requests/decisions"
# The request file of each kind.
PATHS = {"core": CORE_PATH, "operator": OPERATOR_PATH, "packages": PACKAGES_PATH}
KINDS = tuple(PATHS)
# The largest request file that the app reads.
MAX_REQUEST_BYTES = 256 * 1024
MAX_REASON_CHARS = 2000
MAX_PACKAGES = 50
MAX_NAME_CHARS = 100
MAX_SPECIFIER_CHARS = 200
# The core fields that a core request cannot change: the kind of agent, and
# the texts of AGENTS.md and OPERATOR.md.
FIXED_FIELDS = frozenset({"kind", *NOT_IN_CORE})
# Packages that the environment must not hold (``envs/builder.py``).
REFUSED_PACKAGES = frozenset({"pip", "uv"})
# Packages that the app installs itself: the client library of code agents
# (design-code-first 10.3). A request cannot change their requirement line.
APP_PACKAGES = frozenset({"hagent"})
REASON_LINE = re.compile(r"Reason:[ \t]*(.*)", re.IGNORECASE)
# PEP 508 name.
PACKAGE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
# PEP 440 version specifiers, comma-separated: no URL, no marker, no extra.
_CLAUSE = r"(?:===|~=|==|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+"
SPECIFIER = re.compile(rf"\s*{_CLAUSE}\s*(?:,\s*{_CLAUSE}\s*)*")
PACKAGE_KEYS = frozenset({"name", "specifier", "reason"})
# The tables of requests/packages.toml that the app drops (TASK-66.9.2).
DROPPED_TABLES = frozenset({"tool"})


class RequestInvalidError(ValueError):
    """A request file that the app cannot accept. ``problems`` lists each
    reason, as short texts for the agent."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def problems_of(err: DefinitionInvalidError) -> list[str]:
    """The problems of a failed validation of a definition, as short texts.
    Each text names the field and the rule, never the value."""
    out: list[str] = []
    for item in err.details if isinstance(err.details, list) else []:
        if not isinstance(item, dict):
            continue
        loc = ".".join(str(p) for p in item.get("loc") or []) or "definition"
        out.append(f"{loc}: {item.get('msg') or item.get('message') or 'invalid'}")
    return out[:20] or [err.message]


def _invalid(text: str) -> RequestInvalidError:
    return RequestInvalidError([text])


def decode(data: bytes) -> str:
    """The text of a request file. Raise ``RequestInvalidError``."""
    if len(data) > MAX_REQUEST_BYTES:
        msg = f"the file is larger than {MAX_REQUEST_BYTES // 1024} KiB"
        raise _invalid(msg)
    try:
        return data.decode("utf-8").removeprefix("﻿")
    except UnicodeDecodeError as err:
        msg = "the file is not UTF-8 text"
        raise _invalid(msg) from err


def _toml(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        # The message names a line and a column, never the content.
        msg = f"the file is not valid TOML: {err}"
        raise _invalid(msg) from err


def _reason(value: object, where: str = "reason") -> str:
    if not isinstance(value, str) or not value.strip():
        msg = f"{where} must be a text that says why"
        raise _invalid(msg)
    text = value.strip()
    if len(text) > MAX_REASON_CHARS:
        msg = f"{where} has more than {MAX_REASON_CHARS} characters"
        raise _invalid(msg)
    return text


# ------------------------------------------------------------------ core


@dataclass(frozen=True, slots=True)
class CoreRequest:
    """A parsed ``requests/core.toml``: the reason and the merge patch."""

    reason: str
    patch: dict[str, Any]


def parse_core(text: str) -> CoreRequest:
    """Parse a merge patch of the core. Raise ``RequestInvalidError``.

    The check against the current definition is ``apply_core``.
    """
    data = _toml(text)
    reason = _reason(data.pop("reason", None))
    if not data:
        msg = "the request changes no field: add the fields to change"
        raise _invalid(msg)
    fixed = sorted(FIXED_FIELDS & set(data))
    if fixed:
        msg = (
            f"a core request cannot change {', '.join(fixed)}"
            " (OPERATOR.md has its own request file)"
        )
        raise _invalid(msg)
    for section, field in JSON_FIELDS:
        part = data.get(section)
        if isinstance(part, dict) and isinstance(part.get(field), str):
            try:
                part[field] = json.loads(part[field])
            except ValueError as err:
                msg = f"{section}.{field} must be JSON text"
                raise _invalid(msg) from err
    try:
        json.dumps(data)
    except (TypeError, ValueError) as err:
        # TOML dates and times have no JSON form.
        msg = "the request holds a value with no JSON form (a date or a time)"
        raise _invalid(msg) from err
    return CoreRequest(reason, data)


def _merge(target: dict[str, Any], patch: dict[str, Any]) -> None:
    for key, value in patch.items():
        if isinstance(value, dict) and not value:
            # The empty table asks for the default: the validation fills it.
            target.pop(key, None)
        elif isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def apply_core(definition: AgentDefinition, patch: dict[str, Any]) -> AgentDefinition:
    """The definition with the merge patch. Raise ``RequestInvalidError``
    when the result is not a valid definition or changes nothing."""
    data = definition.to_data()
    _merge(data, patch)
    try:
        new = parse_definition(json.dumps(data))
    except DefinitionInvalidError as err:
        raise RequestInvalidError(problems_of(err)) from err
    if new == definition:
        msg = "the request changes no field of the current core"
        raise _invalid(msg)
    return new


# ---------------------------------------------------------- OPERATOR.md


@dataclass(frozen=True, slots=True)
class OperatorRequest:
    """A parsed ``requests/OPERATOR.md``: the reason and the new text."""

    reason: str
    text: str


# The header of OPERATOR.md before TASK-109. Old request rows hold copies.
OPERATOR_HEADER = """\
<!--
OPERATOR.md: the instructions of the operator. The agent must follow them.
hagent writes this file from the agent definition. The agent cannot change
it. To ask for a change, write requests/OPERATOR.md.
-->

"""


def _strip_header(body: str) -> str:
    """Remove the header that the app renders into ``OPERATOR.md``, so that
    a copy of the file does not add a second header at each approval."""
    header = OPERATOR_HEADER.rstrip("\n")
    stripped = body.lstrip("\n")
    if stripped.startswith(header):
        return stripped[len(header) :]
    return body


def parse_operator(text: str) -> OperatorRequest:
    """Parse ``requests/OPERATOR.md``: a first line ``Reason: ...``, then the
    full new text. Raise ``RequestInvalidError``."""
    first, _, rest = text.replace("\r\n", "\n").partition("\n")
    match = REASON_LINE.fullmatch(first.strip())
    if match is None:
        msg = "the first line must be 'Reason: ' and the reason"
        raise _invalid(msg)
    reason = _reason(match.group(1), "the reason line")
    body = _strip_header(rest).strip("\n")
    if not body.strip():
        msg = "the request has no text after the reason line"
        raise _invalid(msg)
    return OperatorRequest(reason, body)


def apply_operator(definition: AgentDefinition, text: str) -> AgentDefinition:
    """The definition with the new operator instructions. Raise
    ``RequestInvalidError``."""
    data = definition.to_data()
    data["operator_instructions"] = text
    try:
        new = parse_definition(json.dumps(data))
    except DefinitionInvalidError as err:
        raise RequestInvalidError(problems_of(err)) from err
    if (definition.operator_instructions or "").strip("\n") == text:
        msg = "the text is the same as the current OPERATOR.md"
        raise _invalid(msg)
    return new


# ------------------------------------------------------------- packages


@dataclass(frozen=True, slots=True)
class PackageItem:
    """One package of ``requests/packages.toml``. ``specifier`` is a PEP 440
    version specifier, or the empty text for any version."""

    name: str
    specifier: str
    reason: str

    @property
    def requirement(self) -> str:
        """The PEP 508 requirement: the name and the specifier."""
        return f"{self.name}{self.specifier}"

    def to_json(self) -> dict[str, str]:
        """The package as JSON data."""
        return {"name": self.name, "specifier": self.specifier, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class PackagesRequest:
    """A parsed ``requests/packages.toml``."""

    reason: str
    packages: tuple[PackageItem, ...]
    # The tables of the file that the app dropped (``tool``): no [tool.uv]
    # table of the agent reaches the environment.
    dropped: tuple[str, ...] = ()


def _package(index: int, item: object) -> PackageItem:
    where = f"package {index + 1}"
    if not isinstance(item, dict):
        msg = f"{where} must be a [[package]] table"
        raise _invalid(msg)
    extra = sorted(set(item) - PACKAGE_KEYS)
    if extra:
        msg = f"{where} has unknown keys: {', '.join(extra)[:200]}"
        raise _invalid(msg)
    name = item.get("name")
    if (
        not isinstance(name, str)
        or not PACKAGE_NAME.fullmatch(name)
        or len(name) > MAX_NAME_CHARS
    ):
        msg = f"{where}: name must be a package name"
        raise _invalid(msg)
    if normalize(name) in REFUSED_PACKAGES:
        msg = f"{where}: the environment must not hold {normalize(name)}"
        raise _invalid(msg)
    if normalize(name) in APP_PACKAGES:
        msg = (
            f"{where}: {normalize(name)} is the client library of the app; "
            "the app sets its version"
        )
        raise _invalid(msg)
    specifier = item.get("specifier", "")
    if not isinstance(specifier, str) or len(specifier) > MAX_SPECIFIER_CHARS:
        msg = f"{where}: specifier must be a version specifier text"
        raise _invalid(msg)
    specifier = specifier.strip()
    if specifier and not SPECIFIER.fullmatch(specifier):
        msg = (
            f"{where}: specifier must be version clauses such as '>=1.2,<2' "
            "(no URL, no marker, no extra)"
        )
        raise _invalid(msg)
    return PackageItem(
        normalize(name),
        re.sub(r"\s+", "", specifier),
        _reason(item.get("reason"), f"{where}: reason"),
    )


_REQUIREMENT = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(.*)", re.DOTALL)


def parse_requirement(index: int, text: str) -> PackageItem:
    """One entry of ``[project].dependencies`` (TASK-109): a package name
    and a version specifier, with the rules of a package request. Raise
    ``RequestInvalidError``."""
    match = _REQUIREMENT.fullmatch(text.strip())
    if match is None:
        msg = f"dependency {index + 1} must be a package name and a specifier"
        raise _invalid(msg)
    item = {"name": match.group(1), "specifier": match.group(2), "reason": "-"}
    return _package(index, item)


def parse_packages(text: str) -> PackagesRequest:
    """Parse ``requests/packages.toml``: one ``[[package]]`` table for each
    package. Raise ``RequestInvalidError``.

    The app drops a ``[tool]`` table (for example ``[tool.uv]``: an index, a
    source or a find-links entry), so it never reaches the environment. The
    file holds nothing else.
    """
    data = _toml(text)
    dropped = tuple(sorted(DROPPED_TABLES & set(data)))
    for name in dropped:
        del data[name]
    extra = sorted(set(data) - {"package"})
    if extra:
        msg = f"the file can hold [[package]] tables only, not {', '.join(extra)[:200]}"
        raise _invalid(msg)
    items = data.get("package")
    if not isinstance(items, list) or not items:
        msg = "the file needs at least one [[package]] table"
        raise _invalid(msg)
    if len(items) > MAX_PACKAGES:
        msg = f"the file has more than {MAX_PACKAGES} packages"
        raise _invalid(msg)
    packages = tuple(_package(i, item) for i, item in enumerate(items))
    names = [p.name for p in packages]
    if len(set(names)) != len(names):
        msg = "a package name occurs twice"
        raise _invalid(msg)
    reason = "; ".join(p.reason for p in packages)[:MAX_REASON_CHARS]
    return PackagesRequest(reason, packages, dropped)
