"""The table of the devices (``push_devices``).

A session has one device at most. The reference to ``login_sessions`` deletes
the row at the end of the session.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final

from hagent_app.storage.database import transaction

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
_HANDHELD: Final = re.compile(r"iPhone|iPad|Android")


@dataclass(frozen=True, slots=True)
class Device:
    """One browser with the notices on."""

    session: str = field(repr=False)
    id: str
    endpoint: str = field(repr=False)
    p256dh: str = field(repr=False)
    auth: str = field(repr=False)
    name: str
    # A phone or tablet: see ``is_handheld``.
    handheld: bool
    created_at: str


def device_name(user_agent: str) -> str:
    """For example ``Chrome on Android``. Only fixed words: the header is a
    text of the browser."""

    def first(names: Iterable[tuple[str, str]], other: str) -> str:
        return next((n for p, n in names if re.search(p, user_agent)), other)

    return f"{first(_BROWSERS, 'Browser')} on {first(_SYSTEMS, 'another device')}"


def is_handheld(user_agent: str) -> bool:
    """True for a phone or tablet. Such a device can be the phone that HA knows,
    so ``pins/notify.py`` sends it no second notice. An unknown system counts as
    a computer. An iPad in its default mode names itself a Mac, so it also counts
    as a computer: a second notice is better than none."""
    return _HANDHELD.search(user_agent) is not None


def read(conn: sqlite3.Connection) -> list[Device]:
    """Each device, oldest first."""
    rows = conn.execute(
        "SELECT session, id, endpoint, p256dh, auth, name, handheld, created_at"
        " FROM push_devices ORDER BY created_at, id"
    ).fetchall()
    return [
        Device(session, id_, endpoint, p256dh, auth, name, bool(handheld), created_at)
        for session, id_, endpoint, p256dh, auth, name, handheld, created_at in rows
    ]


def save(  # noqa: PLR0913 - one value for each column
    conn: sqlite3.Connection,
    *,
    session: str,
    endpoint: str,
    p256dh: str,
    auth: str,
    vapid_key: str,
    name: str,
    handheld: bool,
    now: str,
) -> None:
    """Store the device of a session in place of an older one. The endpoint
    moves from another session: the browser has a new login. Raise
    ``sqlite3.IntegrityError`` when the session ended."""
    with transaction(conn):
        conn.execute(
            "DELETE FROM push_devices WHERE session = ? OR endpoint = ?",
            (session, endpoint),
        )
        conn.execute(
            "INSERT INTO push_devices (session, id, endpoint, p256dh, auth,"
            " vapid_key, name, handheld, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session,
                secrets.token_hex(16),
                endpoint,
                p256dh,
                auth,
                vapid_key,
                name,
                int(handheld),
                now,
            ),
        )


def delete(conn: sqlite3.Connection, device: Device) -> None:
    """Delete the device, but not a newer one of the same session."""
    conn.execute("DELETE FROM push_devices WHERE id = ?", (device.id,))


def delete_other_keys(conn: sqlite3.Connection, vapid_key: str) -> int:
    """Delete the devices of an older VAPID key: no push service takes a notice
    for them any more."""
    return conn.execute(
        "DELETE FROM push_devices WHERE vapid_key <> ?", (vapid_key,)
    ).rowcount
