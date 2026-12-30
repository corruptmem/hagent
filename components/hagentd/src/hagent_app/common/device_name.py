"""The name of a browser for a person (TASK-267.4, TASK-293.14)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Final

_BROWSERS: Final = (
    # The first match wins: most browsers also name Chrome and Safari.
    (r"Edg(e|A|iOS)?/", "Edge"),
    (r"(OPR|OPiOS)/", "Opera"),
    (r"SamsungBrowser/", "Samsung Internet"),
    (r"(Firefox|FxiOS)/", "Firefox"),
    (r"(Chrome|CriOS|Chromium)/", "Chrome"),
    (r"Safari/|AppleWebKit/", "Safari"),
)
_SYSTEMS: Final = (
    (r"iPhone", "iPhone"),
    (r"iPad", "iPad"),
    (r"Android", "Android"),
    (r"Windows", "Windows"),
    (r"CrOS", "ChromeOS"),
    (r"Macintosh|Mac OS X", "Mac"),
    (r"Linux", "Linux"),
)


def device_name(user_agent: str) -> str:
    """For example ``Chrome on Android``. Only fixed words: the header is a
    text of the browser."""

    def first(names: Iterable[tuple[str, str]], other: str) -> str:
        return next((n for p, n in names if re.search(p, user_agent)), other)

    return f"{first(_BROWSERS, 'Browser')} on {first(_SYSTEMS, 'another device')}"
