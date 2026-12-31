"""Which config files of HA an agent can read and change (TASK-300, see
docs/link.md, "Config files").

The app has the same rules in ``hagent_app/ha/config_files.py``. Neither side
trusts the other, so each one has its own code. The tests of both sides read
``docs/config-file-rules.json``.

This module is pure: it opens no file and imports no part of HA.

Terms:

- **Path**: the path of a file below the config folder, with ``/`` between its
  parts.
- **Closed**: a path that no agent can read, change or include.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Iterator
from typing import Any, Final

import yaml  # type: ignore[import-untyped]

MAX_FILE_BYTES: Final = 512 * 1024
MAX_FILES: Final = 20
MAX_CHANGE_BYTES: Final = 1024 * 1024
MAX_PATH: Final = 255
MAX_PARTS: Final = 10
MAX_DEPTH: Final = 60
# The nodes of a YAML text after each alias got its content.
MAX_NODES: Final = 200_000

SUFFIXES: Final = (".yaml", ".yml", ".jinja")
YAML_SUFFIXES: Final = (".yaml", ".yml")
# Folders of the config folder that belong to HA or to another program.
CLOSED_FOLDERS: Final = frozenset(
    {
        "appdaemon",
        "backup",
        "backups",
        "custom_components",
        "deps",
        "esphome",
        "media",
        "node_modules",
        "pyscript",
        "python_scripts",
        "tts",
        "www",
        "zigbee2mqtt",
    }
)
# The routes of the automations change this file (TASK-290).
READ_ONLY: Final = frozenset({"automations.yaml"})
# Control, format, surrogate, private and unassigned characters, and line ends.
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_LOADER: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class RuleError(Exception):
    """A file or a text that the rules refuse. The text is for its author."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def digest(content: str) -> str:
    """The SHA-256 of the bytes of the file."""
    return hashlib.sha256(content.encode()).hexdigest()


def _key(name: str) -> str:
    """The form of a name for a comparison: some file systems do not know the
    case of a letter, or drop a dot at the end."""
    return unicodedata.normalize("NFKC", name).casefold().rstrip(" .")


def closed(parts: tuple[str, ...]) -> str | None:
    """Why the path is closed, or ``None``."""
    for number, name in enumerate(parts):
        key = _key(name)
        if key.startswith(".") or not key:
            return "names that start with a dot are closed"
        if key.startswith("secret"):
            return "names that start with secret are closed"
        if number == 0 and key in CLOSED_FOLDERS:
            return f"the folder {key} is closed"
    return None


def parse_path(path: object, *, write: bool = False) -> tuple[str, ...]:
    """The parts of a permitted path. Raise ``RuleError``."""
    if not isinstance(path, str) or not 1 <= len(path) <= MAX_PATH:
        msg = f"a path is a text of 1 to {MAX_PATH} characters"
        raise RuleError("bad_path", msg)
    if "\\" in path or any(unicodedata.category(c) in _HIDDEN for c in path):
        msg = "the path has a character that is not permitted"
        raise RuleError("bad_path", msg)
    parts = tuple(path.split("/"))
    if len(parts) > MAX_PARTS or any(p in {"", ".", ".."} for p in parts):
        msg = (
            "a path starts at the config folder, for example packages/heating.yaml, "
            f"with no . or .. and at most {MAX_PARTS} parts"
        )
        raise RuleError("bad_path", msg)
    if (why := closed(parts)) is not None:
        raise RuleError("closed_path", why)
    if not parts[-1].endswith(SUFFIXES):
        msg = f"only files with the endings {', '.join(SUFFIXES)} are open"
        raise RuleError("closed_path", msg)
    if write and len(parts) == 1 and _key(parts[0]) in READ_ONLY:
        msg = f"{parts[0]} is read only here: use the commands for automations"
        raise RuleError("closed_path", msg)
    return parts


def _compose(text: str) -> yaml.Node | None:
    """The nodes of the text, with no tag resolved. Raise ``RuleError``."""
    try:
        depth = 0
        # The events come one after the other, so a deep text needs no stack.
        for event in yaml.parse(text, Loader=_LOADER):
            if isinstance(event, yaml.CollectionStartEvent):
                depth += 1
                if depth > MAX_DEPTH:
                    msg = f"the YAML is more than {MAX_DEPTH} levels deep"
                    raise RuleError("invalid", msg)
            elif isinstance(event, yaml.CollectionEndEvent):
                depth -= 1
        found: yaml.Node | None = yaml.compose(text, Loader=_LOADER)
    except yaml.YAMLError as err:
        raise RuleError("invalid", _yaml_text(err)) from None
    return found


def _yaml_text(err: yaml.YAMLError) -> str:
    problem = getattr(err, "problem", None) or "the text is not YAML"
    mark = getattr(err, "problem_mark", None)
    where = "" if mark is None else f" (line {mark.line + 1})"
    return f"YAML: {problem}{where}"


def _inner(node: yaml.Node) -> Iterator[yaml.Node]:
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            yield key
            yield value
    elif isinstance(node, yaml.SequenceNode):
        yield from node.value


def _nodes(root: yaml.Node | None) -> list[yaml.Node]:
    """Each node one time. Raise ``RuleError`` for a node that holds itself, and
    for aliases that make a very large content."""
    if root is None:
        return []
    sizes: dict[int, int] = {}
    order: list[yaml.Node] = []
    open_now: set[int] = set()

    def size(node: yaml.Node) -> int:
        # The depth has a limit, but an alias can add levels.
        ident = id(node)
        if ident in sizes:
            return sizes[ident]
        if ident in open_now or len(open_now) > 4 * MAX_DEPTH:
            raise RuleError("invalid", "an alias of the YAML holds itself")
        open_now.add(ident)
        total = 1 + sum(size(n) for n in _inner(node))
        open_now.discard(ident)
        if total > MAX_NODES:
            raise RuleError("invalid", "the aliases of the YAML make it too large")
        sizes[ident] = total
        order.append(node)
        return total

    size(root)
    return order


def _references(text: str) -> set[tuple[str, str]]:
    """The tags that read another file or the environment, with their value."""
    return {
        (node.tag, str(node.value))
        for node in _nodes(_compose(text))
        if isinstance(node, yaml.ScalarNode)
        and (node.tag.startswith("!include") or node.tag == "!env_var")
    }


def include_target(parts: tuple[str, ...], tag: str, value: str) -> tuple[str, ...]:
    """The path that an include of the file ``parts`` names. Raise
    ``RuleError``."""
    name = f"{tag} {value[:80]}"
    if value.startswith(("/", "~")) or "\\" in value:
        msg = f"{name}: an include must name a path below the config folder"
        raise RuleError("closed_include", msg)
    found = list(parts[:-1])
    for part in value.split("/"):
        if part in {"", "."}:
            continue
        if part != "..":
            found.append(part)
        elif found:
            found.pop()
        else:
            msg = f"{name}: the include leaves the config folder"
            raise RuleError("closed_include", msg)
    target = tuple(found)
    if not target:
        msg = f"{name}: the include would load the whole config folder"
        raise RuleError("closed_include", msg)
    if (why := closed(target)) is not None:
        raise RuleError("closed_include", f"{name}: {why}")
    if tag == "!include" and not target[-1].endswith(YAML_SUFFIXES):
        msg = f"{name}: an include must name a YAML file"
        raise RuleError("closed_include", msg)
    return target


def check_content(
    parts: tuple[str, ...], new: str, old: str | None
) -> list[tuple[str, ...]]:
    """Check the new content of a file. Return the targets of its new includes.
    A tag that the old content has already is no new one. Raise
    ``RuleError``."""
    try:
        size = len(new.encode())
    except UnicodeEncodeError:
        raise RuleError("invalid", "the content is not valid UTF-8 text") from None
    if size > MAX_FILE_BYTES:
        msg = f"the file has {size} bytes; the limit is {MAX_FILE_BYTES}"
        raise RuleError("too_large", msg)
    if "\0" in new:
        raise RuleError("invalid", "the content has a null character")
    if not parts[-1].endswith(YAML_SUFFIXES):
        return []
    known: set[tuple[str, str]] = set()
    if old is not None:
        try:
            known = _references(old)
        except RuleError:
            # The change can repair a broken file.
            known = set()
    targets = []
    for tag, value in sorted(_references(new) - known):
        if tag == "!env_var":
            msg = "a new !env_var is not permitted: it can show a key of the system"
            raise RuleError("closed_include", msg)
        targets.append(include_target(parts, tag, value))
    return targets
