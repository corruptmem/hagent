"""It takes the keys of the providers out of a text.

The recorder knows each key, because the app sends it with each call. So there is one
rule: the record replaces the exact key with ``***``, before it keeps or shows a text.
Three more forms are the same key:

- a key with JSON escapes, for example ``\\u0073k-…`` for ``sk-…``. JSON can also be in
  a string of JSON, and then there are more backslashes;
- a key in two events of a stream. ``record.py`` also masks the texts that it puts
  together from the events, and ``split`` finds such a key in the stream itself;
- the start of a key at the end of a text that still arrives.

It has only the standard library.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

HIDDEN = "***"
# A shorter text is no key. To replace it could change the record.
MIN_KEY = 8
# A visible character of ASCII as a JSON escape, but not a quote or a backslash: these
# two would change the JSON.
ESCAPE = re.compile(r"\\+(?:u00(2[013-9a-f]|[3467][0-9a-f]|5[0-9abd-f])|(/))", re.I)
# The same with no backslash. It finds nothing in most texts, and it is much faster.
MAYBE = re.compile(r"u00[2-7]")
# The longest form of one character: some backslashes and ``u0073``.
FORM = 16
# These fields say to which text of an answer an event belongs.
PLACES = ("type", "output_index", "content_index", "summary_index", "index", "item_id")


def _plain(found: re.Match[str]) -> str:
    return found[2] or chr(int(found[1], 16))


class Mask:
    def __init__(self) -> None:
        self._keys: tuple[str, ...] = ()

    def learn(self, keys: Iterable[str]) -> None:
        new = {k for k in keys if len(k) >= MIN_KEY} - {*self._keys}
        if new:
            # The longest first: one key can be the start of another.
            self._keys = tuple(sorted({*self._keys, *new}, key=len, reverse=True))

    @property
    def reach(self) -> int:
        """The length of the longest form of a key."""
        return FORM * max(map(len, self._keys), default=0)

    def text(self, text: str, *, part: bool = False) -> str:
        """``text`` with no key. A ``part`` has no end yet."""
        text = self._exact(text)
        if MAYBE.search(text) or "\\/" in text:
            plain = ESCAPE.sub(_plain, text)
            if any(key in plain for key in self._keys):
                text = self._exact(plain)
        if part:
            for key in self._keys:
                for size in range(len(key) - 1, MIN_KEY - 1, -1):
                    if text.endswith(key[:size]):
                        return text[:-size] + HIDDEN
        return text

    def _exact(self, text: str) -> str:
        for key in self._keys:
            text = text.replace(key, HIDDEN)
        return text

    def data(self, data: bytes) -> bytes:
        """The same for bytes. They can start or end inside a character."""
        return self.text(data.decode("latin-1")).encode("latin-1")

    def value(self, value: Any, *, part: bool = False) -> Any:
        """The same for each text in a value of JSON."""
        if isinstance(value, str):
            return self.text(value, part=part)
        if isinstance(value, list):
            return [self.value(v, part=part) for v in value]
        if isinstance(value, Mapping):
            return {self.text(k): self.value(v, part=part) for k, v in value.items()}
        return value

    def split(self, events: Iterable[Any], *, part: bool = False) -> bool:
        """Whether more than one event together have a key. This looks at each field,
        also at one that no other program here knows."""
        texts: dict[tuple[Any, ...], list[str]] = {}

        def walk(value: Any, place: tuple[Any, ...]) -> None:
            if isinstance(value, Mapping):
                place += tuple(str(value.get(name)) for name in PLACES)
                for name, each in value.items():
                    walk(each, (*place, name))
            elif isinstance(value, list):
                for each in value:
                    walk(each, place)
            elif isinstance(value, str):
                texts.setdefault(place, []).append(value)

        for event in events:
            walk(event, ())
        whole = ("".join(each) for each in texts.values())
        return any(self.text(text, part=part) != text for text in whole)
