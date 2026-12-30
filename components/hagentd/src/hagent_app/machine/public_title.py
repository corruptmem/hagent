"""The title of an integration without its addresses (design-machine 5.16).

A person or the integration itself gives a config entry its title. Some integrations
use the address of the thing: Ping has its IP address as the title. Each agent sees the
titles, so ``public_title`` takes out what names a place in a network or a mailbox: an
IP or MAC address, a URL and an email address.

It takes out more in doubt: a version number with four parts looks like an IP address.
"""

from __future__ import annotations

import re

GONE = "…"
# The titles of HA are short. The limit bounds the time of the patterns.
MAX_TITLE = 300

_HEX = "[0-9a-f]"
_PATTERNS = (
    # A URL, with all that follows it up to a space.
    r"[a-z][a-z0-9+.\-]*://\S+",
    # An email address, or the user and the host of a login.
    r"[^\s@<>()\[\]]+@[^\s@<>()\[\]]+",
    # IPv6: with "::", or all eight groups (the last two can be an IPv4 address).
    # A MAC address of eight groups has the second form too.
    rf"\[?(?:[0-9a-f:]*{_HEX}::[0-9a-f:.]*|::[0-9a-f:.]*{_HEX}[0-9a-f:.]*"
    rf"|(?:{_HEX}{{1,4}}:){{6,7}}[0-9a-f.]+)(?:%\w+)?\]?(?::\d+)?(?:/\S*)?",
    # A MAC address: pairs, three groups of four, or 12 digits in one word.
    rf"{_HEX}{{2}}(?:[:\-]{_HEX}{{2}}){{5,7}}",
    rf"{_HEX}{{4}}\.{_HEX}{{4}}\.{_HEX}{{4}}",
    rf"(?<![0-9a-z]){_HEX}{{12}}(?![0-9a-z])",
    # IPv4, with a port and a path or a mask.
    r"\d{1,3}(?:\.\d{1,3}){3,}(?::\d+)?(?:/\S*)?",
)
_ADDRESS = re.compile("|".join(f"(?:{p})" for p in _PATTERNS), re.IGNORECASE)


def public_title(title: str) -> str:
    """The title with ``…`` in the place of each address."""
    return _ADDRESS.sub(GONE, title[:MAX_TITLE])
