"""The content of a configuration item of HA, for example of an automation
(TASK-290).

This module is pure. It takes no part in a decision about a right: the names
that it finds help a person, and they can be incomplete.

Terms:

- **Content**: the item as a JSON object, without the field ``id``.
- **Digest**: the SHA-256 of the content. Two contents with one digest are the
  same. The order of the top-level fields does not count, because HA writes
  them in its own order. The order in a nested object counts: HA renders the
  field ``variables`` from the first to the last.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, Final

import yaml

from hagent_app import json_text

# The limits of the content that an agent sends.
MAX_BYTES: Final = 64 * 1024
MAX_DEPTH: Final = 40
MAX_NAME: Final = 255
# The lines before times the lines after that ``diff`` compares. Above it, the
# whole old text goes and the whole new text comes.
MAX_DIFF_WORK: Final = 1_000_000
CONTEXT_LINES: Final = 3

_NAME = re.compile(r"(?<![\w./-])([a-z][a-z0-9_]*\.[a-z0-9_]+)(?![\w/-]|\.\w)")
_SERVICE = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_TARGETS = {
    "device_id": "devices",
    "area_id": "areas",
    "floor_id": "floors",
    "label_id": "labels",
}
# Unicode categories that a person cannot see, or that change how the text
# around them looks: control, format, surrogate, private and separators. Each
# space other than U+0020 is a separator (``Zs``).
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
# Characters of other categories that show nothing: joiners, fillers and
# variation selectors.
_BLANK = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u180f\u2800\u3164\ufe00-\ufe0f"
    "\uffa0\U000e0100-\U000e01ef]"
)


class ContentError(ValueError):
    """The content is not valid. The text is for its author."""


def content(item: Mapping[str, Any]) -> dict[str, Any]:
    """``item`` without its ID."""
    return {k: v for k, v in item.items() if k != "id"}


def digest(item: Mapping[str, Any] | None) -> str | None:
    """The digest of the content, or ``None`` for no item."""
    if item is None:
        return None
    body = {key: item[key] for key in sorted(item) if key != "id"}
    data = json_text.encode(json_text.dumps(body, ensure_ascii=False))
    return hashlib.sha256(data).hexdigest()


def _depth(value: Any, level: int = 1) -> int:
    if level > MAX_DEPTH:
        msg = f"the content is more than {MAX_DEPTH} levels deep"
        raise ContentError(msg)
    inner = value.values() if isinstance(value, dict) else value
    if not isinstance(value, dict | list):
        return level
    return max((_depth(v, level + 1) for v in inner), default=level)


def parse(value: Any, ident: str | None) -> dict[str, Any]:
    """Check content that an agent sent. ``ident`` is the ID of the item that
    it changes, or ``None`` for a new one. Raise ``ContentError``."""
    if not isinstance(value, dict) or not value:
        msg = "config must be an object with the fields of the item"
        raise ContentError(msg)
    if "id" in value and (ident is None or value["id"] != ident):
        msg = (
            "leave out the field id: hagent makes the ID of a new item"
            if ident is None
            else "the field id does not name the item that you change; leave it out"
        )
        raise ContentError(msg)
    _depth(value)
    if json_text.has_non_finite(value):
        msg = "a number of the content is not finite (NaN or Infinity)"
        raise ContentError(msg)
    text = json.dumps(value, ensure_ascii=False)
    try:
        size = len(text.encode())
    except UnicodeEncodeError:
        msg = "the content has a lone surrogate, which is not valid text"
        raise ContentError(msg) from None
    if size > MAX_BYTES:
        msg = f"the content has {size} bytes; the limit is {MAX_BYTES}"
        raise ContentError(msg)
    alias = value.get("alias")
    if (ident is None or alias is not None) and (
        not isinstance(alias, str) or not alias.strip() or len(alias) > MAX_NAME
    ):
        msg = f"alias must be a name of 1 to {MAX_NAME} characters"
        raise ContentError(msg)
    return content(value)


def visible(text: str) -> str:
    """``text`` with each hidden character as ``[U+202E]``. A line end, a tab
    and a normal space stay. Two different texts never look the same: a ``[``
    that starts such a mark in ``text`` shows as ``[U+005B]``."""

    def hides(index: int, c: str) -> bool:
        if c == "[":
            return text.startswith("U+", index + 1)
        if c in "\n\t ":
            return False
        return unicodedata.category(c) in _HIDDEN or _BLANK.match(c) is not None

    return "".join(
        f"[U+{ord(c):04X}]" if hides(i, c) else c for i, c in enumerate(text)
    )


def shows_change(lines: Iterable[DiffLine]) -> bool:
    """True if a difference has a line that a person can see."""
    return any(mark in "+-" for mark, _ in lines)


class _Dumper(yaml.SafeDumper):
    """YAML for a person: no alias, and a text of more lines as a block."""

    def ignore_aliases(self, data: Any) -> bool:
        return True


def _text(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _text)


def to_yaml(item: Mapping[str, Any]) -> str:
    """The content as YAML. A hidden character shows as its number."""
    text: str = yaml.dump(
        content(item),
        Dumper=_Dumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=1_000_000,
    )
    return visible(text)


# One line of a difference: the mark (" ", "+", "-", or "@" for a gap) and the
# text.
type DiffLine = tuple[str, str]


def diff(
    old: Mapping[str, Any] | None, new: Mapping[str, Any] | None
) -> list[DiffLine]:
    """The difference of two contents in YAML. ``None`` is no item. Nothing
    is cut: a gap only stands for lines that are the same. Run it in a thread
    for a large content."""
    before = [] if old is None else to_yaml(old).splitlines()
    after = [] if new is None else to_yaml(new).splitlines()
    return line_diff(before, after)


def line_diff(before: list[str], after: list[str]) -> list[DiffLine]:
    """The difference of two lists of lines (``diff``)."""
    if not before or not after or len(before) * len(after) > MAX_DIFF_WORK:
        return [("-", line) for line in before] + [("+", line) for line in after]
    found: list[DiffLine] = []
    matcher = difflib.SequenceMatcher(None, before, after)
    end = 0
    for group in matcher.get_grouped_opcodes(CONTEXT_LINES):
        if group[0][1] > end:
            found.append(("@", f"{group[0][1] - end} equal lines"))
        for tag, a1, a2, b1, b2 in group:
            if tag == "equal":
                found += [(" ", line) for line in before[a1:a2]]
                continue
            found += [("-", line) for line in before[a1:a2]]
            found += [("+", line) for line in after[b1:b2]]
        end = group[-1][2]
    if found and len(before) > end:
        found.append(("@", f"{len(before) - end} equal lines"))
    return found


def _walk(value: Any, key: str = "") -> Iterator[tuple[str, str]]:
    """Each text with the key that holds it."""
    if isinstance(value, str):
        yield key, value
    elif isinstance(value, dict):
        for name, inner in value.items():
            yield "", name
            yield from _walk(inner, name)
    elif isinstance(value, list):
        for inner in value:
            yield from _walk(inner, key)


def names(item: Mapping[str, Any], known: Callable[[str], bool]) -> dict[str, Any]:
    """What the content names: the entities, the services, the devices, areas,
    floors and labels, and the blueprint. ``known`` tells if HA has an entity.
    ``templates`` is true when a template can name more."""
    found: dict[str, set[str]] = {
        key: set() for key in ("entities", "services", *_TARGETS.values())
    }
    templates = False
    for key, text in _walk(content(item)):
        templates = templates or "{{" in text or "{%" in text
        if key in ("action", "service") and _SERVICE.fullmatch(text):
            found["services"].add(text)
            continue
        if key in _TARGETS:
            found[_TARGETS[key]].add(visible(text))
            continue
        for name in _NAME.findall(text):
            if key == "entity_id" or known(name):
                found["entities"].add(name)
    blueprint = item.get("use_blueprint")
    path = blueprint.get("path") if isinstance(blueprint, Mapping) else None
    return {
        **{key: sorted(values) for key, values in found.items()},
        "blueprint": visible(path) if isinstance(path, str) else None,
        "templates": templates,
    }
