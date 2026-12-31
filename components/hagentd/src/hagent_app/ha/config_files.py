"""The config files of HA: the rules, the difference for the card, and the calls
to the integration (TASK-300, design-machine section 5.20).

The integration has the same rules in ``config_rules.py``. Neither side trusts
the other, so each one has its own code. The tests of both sides read
``docs/config-file-rules.json``.

- **Path**: the path of a file below the config folder of HA.
- **Closed**: a path that no agent can read, change or include.
- **Digest**: the SHA-256 of the bytes of a file.

The integration reads and writes the files. This module opens none.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol

import yaml

from hagent_app.ha.config_items import CONTEXT_LINES, line_diff, visible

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
# The editor of HA writes these files again, and drops comments.
HA_WRITES: Final = frozenset({"automations.yaml", "scenes.yaml", "scripts.yaml"})
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_LOADER: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

TURN_ON: Final = (
    "A person turns it on in Home Assistant: Settings > Devices & services > hagent "
    '> Configure, "Allow hagent to read and change config files"'
)
OPTION_OFF: Final = f"the option for config files is off in Home Assistant. {TURN_ON}"
# The first link revision with the config files.
FILES_REVISION: Final = 27
# The channel code (design-machine section 4.2) of each code of the rules, of the
# link and of the integration.
CODES: Final[Mapping[str, str]] = {
    "bad_message": "bad_request",
    "bad_path": "bad_request",
    "busy": "conflict",
    "changed": "conflict",
    "check_failed": "upstream_error",
    "closed_include": "bad_request",
    "closed_path": "scope_denied",
    "cut": "conflict",
    "failed": "upstream_error",
    "invalid": "bad_request",
    "not_found": "not_found",
    "option_off": "ha_unavailable",
    "too_large": "too_large",
    "undo_changed": "conflict",
    "unavailable": "ha_unavailable",
}


class FileError(Exception):
    """A refused call. ``unsure``: the integration can have got a write, and the
    app does not know its result."""

    def __init__(self, code: str, message: str, *, unsure: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.unsure = unsure

    @property
    def channel_code(self) -> str:
        return CODES.get(self.code, "upstream_error")


@dataclass(frozen=True, slots=True)
class LinkState:
    """What the app knows of the integration. ``boot`` changes at each start of
    HA. ``allowed`` is the option of HA, and ``None`` before the integration
    said it."""

    connected: bool = False
    current: bool = False
    allowed: bool | None = None
    boot: str | None = None

    @property
    def name(self) -> str:
        """The state for the UI."""
        if not self.connected:
            return "no_link"
        if not self.current:
            return "old_integration"
        if self.allowed is None:
            return "unknown"
        return "on" if self.allowed else "off"

    @property
    def problem(self) -> FileError | None:
        """Why no call can work now."""
        if not self.connected:
            msg = "the hagent integration in Home Assistant is not connected"
            return FileError("unavailable", msg)
        if not self.current:
            msg = (
                "the hagent integration in Home Assistant is too old for config files "
                f"(it needs link revision {FILES_REVISION}). A person must update "
                "the hagent integration, then restart Home Assistant"
            )
            return FileError("unavailable", msg)
        if self.allowed is False:
            return FileError("option_off", OPTION_OFF)
        return None


class FilesLink(Protocol):
    """The calls to the integration (``link/component.py``)."""

    def files_state(self) -> LinkState: ...

    async def ask_files(
        self,
        op: str,
        fields: Mapping[str, Any],
        timeout: float,  # noqa: ASYNC109 - the deadline of the answer
    ) -> dict[str, Any]:
        """Raise ``FileError``."""


# ------------------------------------------------------------- the rules


def digest(content: str | None) -> str | None:
    """The digest of a file, or ``None`` for no file."""
    return None if content is None else hashlib.sha256(content.encode()).hexdigest()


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
    """The parts of a permitted path. Raise ``FileError``."""
    if not isinstance(path, str) or not 1 <= len(path) <= MAX_PATH:
        msg = f"a path is a text of 1 to {MAX_PATH} characters"
        raise FileError("bad_path", msg)
    if "\\" in path or any(unicodedata.category(c) in _HIDDEN for c in path):
        msg = "the path has a character that is not permitted"
        raise FileError("bad_path", msg)
    parts = tuple(path.split("/"))
    if len(parts) > MAX_PARTS or any(p in {"", ".", ".."} for p in parts):
        msg = (
            "a path starts at the config folder, for example packages/heating.yaml, "
            f"with no . or .. and at most {MAX_PARTS} parts"
        )
        raise FileError("bad_path", msg)
    if (why := closed(parts)) is not None:
        raise FileError("closed_path", why)
    if not parts[-1].endswith(SUFFIXES):
        msg = f"only files with the endings {', '.join(SUFFIXES)} are open"
        raise FileError("closed_path", msg)
    if write and len(parts) == 1 and _key(parts[0]) in READ_ONLY:
        msg = (
            f"{parts[0]} is read only here: change an automation with the commands "
            "for automations"
        )
        raise FileError("closed_path", msg)
    return parts


def _compose(text: str) -> yaml.Node | None:
    try:
        depth = 0
        # The events come one after the other, so a deep text needs no stack.
        for event in yaml.parse(text, Loader=_LOADER):
            if isinstance(event, yaml.CollectionStartEvent):
                depth += 1
                if depth > MAX_DEPTH:
                    msg = f"the YAML is more than {MAX_DEPTH} levels deep"
                    raise FileError("invalid", msg)
            elif isinstance(event, yaml.CollectionEndEvent):
                depth -= 1
        found: yaml.Node | None = yaml.compose(text, Loader=_LOADER)
    except yaml.YAMLError as err:
        problem = getattr(err, "problem", None) or "the text is not YAML"
        mark = getattr(err, "problem_mark", None)
        where = "" if mark is None else f" (line {mark.line + 1})"
        raise FileError("invalid", f"YAML: {problem}{where}") from None
    return found


def _inner(node: yaml.Node) -> Iterator[yaml.Node]:
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            yield key
            yield value
    elif isinstance(node, yaml.SequenceNode):
        yield from node.value


def _nodes(root: yaml.Node | None) -> list[yaml.Node]:
    """Each node one time. Raise ``FileError`` for a node that holds itself,
    and for aliases that make a very large content."""
    if root is None:
        return []
    sizes: dict[int, int] = {}
    order: list[yaml.Node] = []
    open_now: set[int] = set()

    def size(node: yaml.Node) -> int:
        ident = id(node)
        if ident in sizes:
            return sizes[ident]
        # The depth has a limit, but an alias can add levels.
        if ident in open_now or len(open_now) > 4 * MAX_DEPTH:
            raise FileError("invalid", "an alias of the YAML holds itself")
        open_now.add(ident)
        total = 1 + sum(size(n) for n in _inner(node))
        open_now.discard(ident)
        if total > MAX_NODES:
            raise FileError("invalid", "the aliases of the YAML make it too large")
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


def _include_target(parts: tuple[str, ...], tag: str, value: str) -> tuple[str, ...]:
    name = f"{tag} {value[:80]}"
    if value.startswith(("/", "~")) or "\\" in value:
        msg = f"{name}: an include must name a path below the config folder"
        raise FileError("closed_include", msg)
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
            raise FileError("closed_include", msg)
    target = tuple(found)
    if not target:
        msg = f"{name}: the include would load the whole config folder"
        raise FileError("closed_include", msg)
    if (why := closed(target)) is not None:
        raise FileError("closed_include", f"{name}: {why}")
    if tag == "!include" and not target[-1].endswith(YAML_SUFFIXES):
        msg = f"{name}: an include must name a YAML file"
        raise FileError("closed_include", msg)
    return target


def check_content(
    parts: tuple[str, ...], new: str, old: str | None
) -> list[tuple[str, ...]]:
    """Check the new content of a file. Return the targets of its new
    includes. A tag that the old content has already is no new one. Raise
    ``FileError``. Run it in a thread for a large content."""
    try:
        size = len(new.encode())
    except UnicodeEncodeError:
        raise FileError("invalid", "the content is not valid UTF-8 text") from None
    if size > MAX_FILE_BYTES:
        msg = f"the file has {size} bytes; the limit is {MAX_FILE_BYTES}"
        raise FileError("too_large", msg)
    if "\0" in new:
        raise FileError("invalid", "the content has a null character")
    if not parts[-1].endswith(YAML_SUFFIXES):
        return []
    known: set[tuple[str, str]] = set()
    if old is not None:
        try:
            known = _references(old)
        except FileError:
            # The change can repair a broken file.
            known = set()
    targets = []
    for tag, value in sorted(_references(new) - known):
        if tag == "!env_var":
            msg = "a new !env_var is not permitted: it can show a key of the system"
            raise FileError("closed_include", msg)
        targets.append(_include_target(parts, tag, value))
    return targets


# ------------------------------------------------------------ the card

# A key that names a secret, with a value that the YAML holds itself.
_SECRET_KEY = re.compile(
    r"(?i)(pass(word|wd|phrase|code)?|token|secret|api[_-]?key|credentials?|"
    r"private[_-]?key|access[_-]?key|encryption[_-]?key|bearer|webhook_id|\bpin)"
    r"[\"']?\s*[:=]\s*(?!\s*[\"']?(!secret|!include|\{\{|\{%|null\b|~|\$|#|$))\S"
)
_SECRET_TEXT = re.compile(
    r"(?i)(://[^/\s:@]+:[^/\s@]+@|\bbearer\s+[\w.~+/-]{8,}|-----BEGIN|"
    r"\beyJ[\w-]{10,}\.[\w-]{10,})"
)
# One long word with letters and digits, as a key has.
_LONG_WORD = re.compile(r"(?<![\w/.-])[A-Za-z0-9+_-]{24,}={0,2}(?![\w/.-])")
_USES_SECRET = re.compile(r"!secret\b")
_RUNS = re.compile(
    r"\b(shell_command|command_line|python_script|pyscript|rest_command|hassio|"
    r"downloader|webhook)\b"
)


def warnings_of(line: str) -> list[str]:
    """What a person must look at in one line: ``secret`` (it looks like a
    secret), ``uses_secret`` (it names a value of secrets.yaml) and ``runs`` (it
    can run a program or send data out)."""
    found = []
    if (
        _SECRET_KEY.search(line)
        or _SECRET_TEXT.search(line)
        or any(
            re.search(r"\d", w) and re.search(r"[A-Za-z]", w)
            for w in _LONG_WORD.findall(line)
        )
    ):
        found.append("secret")
    if _USES_SECRET.search(line):
        found.append("uses_secret")
    if _RUNS.search(line):
        found.append("runs")
    return found


def _lines(text: str | None) -> list[str]:
    """The lines for a person. A hidden character shows as its number, also the
    one of another line end. No text of a file can look like the last mark
    (``visible`` changes a ``[U+``)."""
    if not text:
        return []
    lines = visible(text).split("\n")
    if lines[-1]:
        lines[-1] += "[U+: no line end]"
    else:
        lines.pop()
    return lines


def file_diff(old: str | None, new: str | None) -> list[dict[str, Any]]:
    """The difference of one file. Nothing is cut: an ``@`` only stands for lines
    that are the same. Run it in a thread."""
    before, after = _lines(old), _lines(new)
    # The equal start and end first: a small change of a long file stays small.
    limit = min(len(before), len(after))
    start = 0
    while start < limit and before[start] == after[start]:
        start += 1
    end = 0
    while end < limit - start and before[-1 - end] == after[-1 - end]:
        end += 1
    first = max(0, start - CONTEXT_LINES)
    last = max(0, end - CONTEXT_LINES)
    found = line_diff(
        before[first : len(before) - last], after[first : len(after) - last]
    )
    if found and first:
        found.insert(0, ("@", f"{first} equal lines"))
    if found and last:
        found.append(("@", f"{last} equal lines"))
    return [
        {
            "mark": mark,
            "text": text,
            "warnings": [] if mark in "@-" else warnings_of(text),
        }
        for mark, text in found
    ]


def change_digest(
    files: Iterable[tuple[str, str | None, str | None]], no_undo: str | None = None
) -> str:
    """One digest for a change: over the path, the old digest and the new digest
    of each file, and over the reason why it has no undo. An approval names it."""
    rows = "\n".join(
        f"{len(path.encode())}:{path} {old or '-'} {new or '-'}"
        for path, old, new in sorted(files, key=lambda f: f[0])
    )
    if no_undo is not None:
        rows += f"\nno undo: {no_undo}"
    return hashlib.sha256(rows.encode(errors="replace")).hexdigest()
