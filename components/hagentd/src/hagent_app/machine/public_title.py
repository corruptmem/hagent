"""The title of an integration without its addresses (design-machine 5.16).

A person or the integration itself gives a config entry its title. Some integrations
use the address of the thing: Ping has its IP address as the title. Each agent sees the
titles, so ``public_title`` takes out what names a place in a network or a mailbox: an
IP or MAC address, a URL and an email address.

It takes out more in doubt: a version number with four parts looks like an IP address.

HA does not limit a title, and the app reads all titles on the event loop. So each
pattern looks at a bounded number of characters from one start, or it can start only
once in a word. The time then grows with the length of the title, not with its square.
"""

from __future__ import annotations

import re
from functools import lru_cache

GONE = "…"
# The app looks at this much of a title, and shows this much of the result.
MAX_RAW = 500
MAX_SHOWN = 200

_HEX = "[0-9a-f]"
_V4 = r"\d{1,3}(?:\.\d{1,3}){3}"
_GROUPS = rf"{_HEX}{{1,4}}(?::{_HEX}{{1,4}}){{0,6}}"
_TAIL = rf"(?:{_HEX}{{1,4}}:){{0,6}}(?:{_V4}|{_HEX}{{1,4}})"
# What an email address does not hold. It is also where one can start.
_ENDS = r"\s<>()\[\]"
_PLACES = re.compile(
    # A URL, with all that follows it up to a space.
    r"[a-z][a-z0-9+.\-]{0,20}://\S*"
    # An email address, or the user and the host of a login.
    rf"|(?<![^@{_ENDS}])[^@{_ENDS}]++@[^{_ENDS}]+",
    re.IGNORECASE,
)
_ADDRESSES = re.compile(
    # IPv6: with "::", or with all its groups. It is no part of a longer word, so a name
    # such as Cafe::Door stays. A MAC address of eight groups has the second form too.
    rf"\[?(?<![0-9a-z])(?:{_GROUPS}::(?:{_TAIL})?|::{_TAIL}"
    rf"|(?:{_HEX}{{1,4}}:){{6}}(?:{_V4}|{_HEX}{{1,4}}:{_HEX}{{1,4}}))(?![0-9a-z])"
    r"(?:%\w+)?\]?(?::\d+)?(?:/\S*)?"
    # A MAC address: pairs, three groups of four, or 12 digits in one word.
    rf"|{_HEX}{{2}}(?:[:\-]{_HEX}{{2}}){{5,7}}"
    rf"|{_HEX}{{4}}\.{_HEX}{{4}}\.{_HEX}{{4}}"
    rf"|(?<![0-9a-z]){_HEX}{{12}}(?![0-9a-z])"
    # IPv4, with a port and a path or a mask.
    rf"|{_V4}(?:\.\d{{1,3}})*(?::\d+)?(?:/\S*)?",
    re.IGNORECASE,
)


def masked(text: str) -> str:
    """The text with ``…`` in the place of each address."""
    return _ADDRESSES.sub(GONE, _PLACES.sub(GONE, text))


def public_title(title: str) -> str:
    """The title for each agent. A cut never leaves a part of an address: the app takes
    the addresses out before it cuts the result, and drops the word at the end of a
    longer title."""
    if len(title) > MAX_RAW:
        # No address has a space. The first part of a cut word can be a part of one.
        whole = title[: MAX_RAW + 1]
        end = next((n for n in range(MAX_RAW, -1, -1) if whole[n].isspace()), 0)
        title = whole[:end] + GONE
    return _shown(title)


# The app reads the same titles again and again.
@lru_cache(maxsize=2048)
def _shown(title: str) -> str:
    shown = masked(title)
    return shown if len(shown) <= MAX_SHOWN else shown[:MAX_SHOWN].rstrip() + GONE
