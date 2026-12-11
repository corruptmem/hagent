"""The skill format: a ``SKILL.md`` file with optional files.

The format follows the published Agent Skills format. A skill is a folder.
The folder holds ``SKILL.md`` and optional other files, for example
``references/guide.md`` or ``scripts/check.py``. ``SKILL.md`` starts with a
YAML front matter between two ``---`` lines. The front matter must set:

- ``name``: 1 to 64 lower-case letters, digits and hyphens. A hyphen
  cannot start or end the name, and two hyphens cannot follow each other.
- ``description``: 1 to 1024 characters. It says what the skill does and
  when to use it.

It can also set ``license``, ``compatibility``, ``metadata`` (a map of
strings) and ``allowed-tools``. The app keeps these as text. It never uses
``allowed-tools``: a skill never grants a tool or a scope (design section
13.7). The Markdown after the front matter is the body: the instructions.

The app keeps text files only. An import skips binary files and reports
them. Every limit in this module applies to an import and to an agent write.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import yaml

SKILL_FILE = "SKILL.md"
MAX_NAME = 64
MAX_DESCRIPTION = 1024
MAX_FRONT_MATTER_BYTES = 8 * 1024
MAX_SKILL_MD_BYTES = 64 * 1024
MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 50
MAX_TOTAL_BYTES = 1024 * 1024
MAX_PATH = 200
# The most parts of the path of a skill file: folders and the file name.
MAX_DEPTH = 10

_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_PATH_PART = re.compile(r"^[A-Za-z0-9_.\-]+$")
_OPTIONAL_TEXT = ("license", "compatibility", "allowed-tools")


# What PyYAML raises for a bad value next to ``YAMLError``: a plain
# ``ValueError`` for a date with month 13, an ``IndexError`` for an empty
# ``!!int``, and more. A front matter can come from a stranger, so each of
# them is an error of the text and not of the app.
_YAML_FAULTS = (
    yaml.YAMLError,
    RecursionError,
    ValueError,
    ArithmeticError,
    LookupError,
    AttributeError,
    TypeError,
)


# The most levels of lists and maps in a front matter.
MAX_NESTING = 20
_OPENING = (
    yaml.BlockSequenceStartToken,
    yaml.BlockMappingStartToken,
    yaml.FlowSequenceStartToken,
    yaml.FlowMappingStartToken,
)
_CLOSING = (yaml.BlockEndToken, yaml.FlowSequenceEndToken, yaml.FlowMappingEndToken)


class SkillFormatError(ValueError):
    """The text is not a valid skill. ``code`` is a stable error code."""

    def __init__(self, message: str, code: str = "invalid_skill") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class SkillDoc:
    """One parsed skill: the ``SKILL.md`` text and the other files.

    ``extra`` holds the optional front matter fields: ``license``,
    ``compatibility``, ``metadata`` and ``allowed-tools``.
    """

    name: str
    description: str
    body: str
    text: str
    files: Mapping[str, str] = field(default_factory=dict)
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def size(self) -> int:
        """The size of ``SKILL.md`` and the files, in UTF-8 bytes."""
        return _bytes(self.text) + sum(_bytes(t) for t in self.files.values())

    def sha256(self) -> str:
        """A hash over ``SKILL.md`` and the files, in path order."""
        digest = hashlib.sha256()
        digest.update(self.text.encode())
        for path in sorted(self.files):
            digest.update(b"\0" + path.encode() + b"\0" + self.files[path].encode())
        return digest.hexdigest()


def _bytes(text: str) -> int:
    """The size in UTF-8. Half of a surrogate pair has no UTF-8 form, and
    neither the database nor a JSON answer can hold it: refuse it."""
    try:
        return len(text.encode())
    except UnicodeEncodeError as err:
        msg = "the skill holds text that is not valid Unicode"
        raise SkillFormatError(msg) from err


def check_name(name: object) -> str:
    """Check a skill name. Return it."""
    if not isinstance(name, str) or not name:
        msg = "the skill name must be a non-empty string"
        raise SkillFormatError(msg)
    if len(name) > MAX_NAME or not _NAME.fullmatch(name):
        msg = (
            f"not a valid skill name: {name[:80]!r}. Use 1 to {MAX_NAME} "
            "lower-case letters, digits and single hyphens, with no hyphen "
            "at the start or end"
        )
        raise SkillFormatError(msg)
    return name


def check_description(description: object) -> str:
    """Check a skill description. Return it without outer spaces."""
    if not isinstance(description, str) or not description.strip():
        msg = "the skill description must be a non-empty string"
        raise SkillFormatError(msg)
    text = description.strip()
    if len(text) > MAX_DESCRIPTION:
        msg = f"the skill description has more than {MAX_DESCRIPTION} characters"
        raise SkillFormatError(msg)
    _bytes(text)
    return text


def check_path(path: object) -> str:
    """Check the relative path of a skill file. Return it."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH:
        msg = f"a skill file path has 1 to {MAX_PATH} characters"
        raise SkillFormatError(msg, "invalid_path")
    parts = path.split("/")
    if any(p in {"", ".", ".."} or not _PATH_PART.fullmatch(p) for p in parts):
        msg = (
            f"not a valid skill file path: {path!r}. Use letters, digits, "
            "'_', '-', '.' and '/', with no empty, '.' or '..' parts"
        )
        raise SkillFormatError(msg, "invalid_path")
    if len(parts) > MAX_DEPTH:
        msg = f"a skill file path has at most {MAX_DEPTH} parts"
        raise SkillFormatError(msg, "invalid_path")
    if path == SKILL_FILE:
        msg = f"{SKILL_FILE} is the main file, not an extra file"
        raise SkillFormatError(msg, "invalid_path")
    return path


def _check_tokens(front: str) -> None:
    """Refuse YAML that costs much: an anchor or an alias can make a huge
    value, and deep brackets keep PyYAML busy for seconds."""
    problem = ""
    depth = 0
    try:
        for token in yaml.scan(front, Loader=yaml.SafeLoader):
            if isinstance(token, yaml.AliasToken | yaml.AnchorToken):
                problem = "must not use YAML anchors or aliases"
            elif isinstance(token, _OPENING):
                depth += 1
                if depth > MAX_NESTING:
                    problem = f"has more than {MAX_NESTING} levels"
            elif isinstance(token, _CLOSING):
                depth -= 1
            if problem:
                break
    except _YAML_FAULTS as err:
        msg = f"the front matter is not valid YAML: {err}"
        raise SkillFormatError(msg) from err
    if problem:
        msg = f"the front matter {problem}"
        raise SkillFormatError(msg)


def _split(text: str) -> tuple[str, str]:
    """Split ``SKILL.md`` into the front matter and the body."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        msg = f"{SKILL_FILE} must start with a '---' line and a YAML front matter"
        raise SkillFormatError(msg)
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            front = "\n".join(lines[1:index])
            body = "\n".join(lines[index + 1 :])
            return front, body
    msg = f"the front matter of {SKILL_FILE} has no closing '---' line"
    raise SkillFormatError(msg)


def _extra(data: Mapping[str, Any]) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    for key in _OPTIONAL_TEXT:
        value = data.get(key)
        if value is None:
            continue
        if isinstance(value, list) and key == "allowed-tools":
            value = " ".join(str(v) for v in value)
        if not isinstance(value, str | int | float):
            msg = f"the front matter field {key!r} must be text"
            raise SkillFormatError(msg)
        extra[key] = str(value)[:MAX_DESCRIPTION]
    metadata = data.get("metadata")
    if metadata is not None:
        if not isinstance(metadata, Mapping):
            msg = "the front matter field 'metadata' must be a map"
            raise SkillFormatError(msg)
        extra["metadata"] = {
            str(k)[:MAX_NAME]: str(v)[:MAX_DESCRIPTION]
            for k, v in list(metadata.items())[:50]
        }
    _bytes(json.dumps(extra, ensure_ascii=False))
    return extra


def parse_skill(text: object, files: Mapping[str, object] | None = None) -> SkillDoc:
    """Parse and check ``SKILL.md`` text and the extra files.

    Line ends become ``\\n``. Raise ``SkillFormatError``.
    """
    if not isinstance(text, str):
        msg = f"{SKILL_FILE} must be text"
        raise SkillFormatError(msg)
    text = text.replace("\r\n", "\n").lstrip("﻿")
    if _bytes(text) > MAX_SKILL_MD_BYTES:
        msg = f"{SKILL_FILE} is larger than {MAX_SKILL_MD_BYTES} bytes"
        raise SkillFormatError(msg, "too_large")
    front, body = _split(text)
    if _bytes(front) > MAX_FRONT_MATTER_BYTES:
        msg = f"the front matter is larger than {MAX_FRONT_MATTER_BYTES} bytes"
        raise SkillFormatError(msg, "too_large")
    _check_tokens(front)
    try:
        data = yaml.safe_load(front)
        if not isinstance(data, Mapping):
            msg = "the front matter must be a YAML map"
            raise SkillFormatError(msg)  # noqa: TRY301 - one place for the faults
        extra = _extra(data)
    except SkillFormatError:
        raise
    except _YAML_FAULTS as err:
        msg = f"the front matter is not valid YAML: {err}"
        raise SkillFormatError(msg) from err
    name = check_name(data.get("name"))
    description = check_description(data.get("description"))
    if not body.strip():
        msg = f"{SKILL_FILE} has no instructions after the front matter"
        raise SkillFormatError(msg)
    checked = check_files(files or {}, base=_bytes(text))
    return SkillDoc(name, description, body.strip("\n"), text, checked, extra)


def check_files(files: Mapping[str, object], *, base: int = 0) -> dict[str, str]:
    """Check the extra files: paths, count and sizes. Return a sorted copy."""
    if len(files) > MAX_FILES:
        msg = f"a skill has at most {MAX_FILES} extra files"
        raise SkillFormatError(msg, "too_large")
    total = base
    checked: dict[str, str] = {}
    for path in sorted(files):
        content = files[path]
        check_path(path)
        if not isinstance(content, str):
            msg = f"the skill file {path!r} must be text"
            raise SkillFormatError(msg)
        content = content.replace("\r\n", "\n")
        size = _bytes(content)
        if size > MAX_FILE_BYTES:
            msg = f"the skill file {path!r} is larger than {MAX_FILE_BYTES} bytes"
            raise SkillFormatError(msg, "too_large")
        total += size
        checked[path] = content
    if total > MAX_TOTAL_BYTES:
        msg = f"the skill is larger than {MAX_TOTAL_BYTES} bytes in total"
        raise SkillFormatError(msg, "too_large")
    return checked


def compose_skill(
    name: str,
    description: str,
    body: str,
    files: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> SkillDoc:
    """Write ``SKILL.md`` text from the parts, then parse and check it."""
    front: dict[str, Any] = {
        "name": check_name(name),
        "description": check_description(description),
    }
    front.update(extra or {})
    text = (
        "---\n"
        + yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=1000)
        + "---\n\n"
        + body.strip("\n")
        + "\n"
    )
    return parse_skill(text, files)


def extra_json(doc: SkillDoc) -> str:
    """The optional front matter fields as JSON text, for storage.

    ``_extra`` keeps each value as text, so a YAML ``.nan`` or ``.inf`` is
    the text ``nan`` or ``inf``. ``allow_nan=False`` keeps that true.
    """
    return json.dumps(
        dict(doc.extra), sort_keys=True, ensure_ascii=False, allow_nan=False
    )
