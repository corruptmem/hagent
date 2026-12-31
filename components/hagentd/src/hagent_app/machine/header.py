"""The header links of machine agents (design-machine section 5.7.9).

A **header link** is a link that a machine agent puts into the header of its
page. Its target is a ``ui`` port of the same agent, or an ``https`` address.

The agent is not trusted. So the label is one line of plain text with no
hidden character, the icon is a name of a fixed list, and the address has a
strict form. The app stores a port by its name and never an address of the
app: the management API makes the address of the sandbox origin at each read
(``status_api.py``). A link to a port that is gone stays, and it is off.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from ipaddress import AddressValueError, IPv4Address
from typing import Any

from hagent_app.machine import ports as port_rows
from hagent_app.storage.database import Database, transaction

MAX_LINKS = 6
MAX_LABEL = 24
MAX_URL = 2000
MAX_CHANGES_PER_HOUR = 60
# The mode of a port that a person can open as a page.
PORT_MODE = "ui"
DEFAULT_ICON = "link"
# The UI draws each one (``HeaderLinks.tsx``). No control of hagent uses them.
ICONS = (
    DEFAULT_ICON,
    "book",
    "calendar",
    "camera",
    "chart",
    "home",
    "list",
    "map",
    "star",
)
_KEY = re.compile(r"[a-z0-9_-]{1,32}")
_LABEL_PART = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# An address with a host name and no user name. The rest is printable ASCII
# with no space, quote, bracket or backslash.
_URL = re.compile(
    rf"https://(?P<host>{_LABEL_PART}(?:\.{_LABEL_PART})*)"
    r"(?P<port>:[0-9]{1,5})?"
    r"(?P<rest>[/?#][A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]*)?",
    re.IGNORECASE | re.ASCII,
)
# The characters that a person cannot see, but with a category of visible ones or of
# marks: the fillers of Hangul and Khmer, the empty Braille pattern, the joiner of marks
# and the variation selectors.
_HIDDEN = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0"
    "\U000e0100-\U000e01ef]"
)
# The marks on one character: some scripts need two. More of them leave the line.
MAX_MARKS = 2
MAX_HOST = 253
# A browser reads a host with such an end as an IPv4 address.
_NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*", re.ASCII)
_MAX_PORT = 65535
HTTPS_PORT = 443
# The code of each refused declaration.
BAD = "bad_request"
_FIELDS = frozenset({"label", "icon", "port", "path", "url"})


class HeaderError(Exception):
    """A refused link, with a code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Link:
    """One header link. It has ``port`` or ``url``. ``path`` is ``None`` for
    the path of the port."""

    key: str
    label: str
    icon: str
    port: str | None = None
    path: str | None = None
    url: str | None = None

    @property
    def host(self) -> str | None:
        """The host of an outside address, with its port."""
        found = _URL.fullmatch(self.url) if self.url else None
        return None if found is None else found["host"] + (found["port"] or "")

    def to_json(self, ports: dict[str, port_rows.Port]) -> dict[str, Any]:
        """The ``<link>`` object. ``ports`` are the ports of the agent."""
        target = None if self.port is None else ports.get(self.port)
        on = self.url is not None or (target is not None and target.mode == PORT_MODE)
        path = self.path
        if path is None and target is not None:
            path = target.path
        return {
            "key": self.key,
            "label": self.label,
            "icon": self.icon,
            "port": self.port,
            "path": path,
            "url": self.url,
            "host": self.host,
            "state": "active" if on else "off",
        }


def _label(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    # Only a short text: the lines below read each character.
    if fits := 1 <= len(text) <= MAX_LABEL:
        text = unicodedata.normalize("NFC", text)
        fits = len(text) <= MAX_LABEL
    kinds = [unicodedata.category(c) for c in text] if fits else []
    marks = "".join("m" if k[0] == "M" else "x" for k in kinds)
    if (
        not fits
        # Control, format (also the ones that turn the direction), private and
        # unknown characters, and the line ends of Unicode.
        or any(k[0] == "C" or k in {"Zl", "Zp"} for k in kinds)
        or not any(k[0] in "LNPS" for k in kinds)
        or _HIDDEN.search(text)
        or marks.startswith("m")
        or "m" * (MAX_MARKS + 1) in marks
    ):
        msg = (
            f"the label must be one line of 1 to {MAX_LABEL} characters, with no"
            " hidden character and no stack of accents"
        )
        raise HeaderError(BAD, msg)
    return text


def _real_name(label: str) -> bool:
    """False for an international name (``xn--``) that no browser can read."""
    if not label.startswith("xn--"):
        return True
    try:
        label.encode("ascii").decode("idna")
    except UnicodeError:
        return False
    return True


def _url(value: Any) -> str:
    fits = isinstance(value, str) and len(value) <= MAX_URL
    found = _URL.fullmatch(value) if fits else None
    msg = (
        f"url must be an https address of at most {MAX_URL} ASCII characters, with a"
        " host name and no user name or password"
    )
    if found is None:
        raise HeaderError(BAD, msg)
    host = found["host"].lower()
    if len(host) > MAX_HOST or not all(map(_real_name, host.split("."))):
        raise HeaderError(BAD, msg)
    if _NUMBER.fullmatch(host.rsplit(".", 1)[-1]):
        try:
            IPv4Address(host)
        except AddressValueError:
            raise HeaderError(BAD, msg) from None
    number = int(found["port"][1:]) if found["port"] else HTTPS_PORT
    if not 1 <= number <= _MAX_PORT:
        raise HeaderError(BAD, msg)
    # The same form as in a browser.
    port = "" if number == HTTPS_PORT else f":{number}"
    return f"https://{host}{port}{found['rest'] or ''}"


def parse(key: str, body: Any) -> Link:
    """Check one declaration. Raise ``HeaderError``."""
    if not _KEY.fullmatch(key):
        raise HeaderError(BAD, "the key of a link has 1 to 32 characters [a-z0-9_-]")
    if not isinstance(body, dict):
        raise HeaderError(BAD, "the body must be a JSON object")
    if extra := set(body) - _FIELDS:
        raise HeaderError(BAD, f"unknown fields: {', '.join(sorted(extra))}")
    label = _label(body.get("label"))
    icon = body.get("icon", DEFAULT_ICON)
    if icon not in ICONS:
        raise HeaderError(BAD, f"icon must be one of: {', '.join(ICONS)}")
    port, path, url = body.get("port"), body.get("path"), body.get("url")
    if (port is None) == (url is None):
        raise HeaderError(BAD, "a link needs port or url, and not both")
    if url is not None:
        if path is not None:
            raise HeaderError(BAD, "only a link to a port has a path")
        return Link(key, label, icon, url=_url(url))
    if not isinstance(port, str) or not port_rows.NAME.fullmatch(port):
        raise HeaderError(BAD, "port must be the name of a ui port of yours")
    if path is not None and not port_rows.clean_path(path):
        msg = (
            f"path must be an absolute path of at most {port_rows.MAX_PATH}"
            " characters, with no '.' or '..' segment, no '//', no '%', no query"
        )
        raise HeaderError(BAD, msg)
    return Link(key, label, icon, port=port, path=path)


def read(conn: sqlite3.Connection, agent_id: str) -> list[dict[str, Any]]:
    """The ``<link>`` objects of the agent, the oldest key first."""
    ports = {p.name: p for p in port_rows.list_ports(conn, agent_id)}
    return [
        Link(r[0], r[1], r[2], r[3], r[4], r[5]).to_json(ports)
        for r in conn.execute(
            "SELECT key, label, icon, port, path, url FROM machine_header_links"
            " WHERE agent_id = ? ORDER BY created_at, rowid",
            (agent_id,),
        )
    ]


def _save(conn: sqlite3.Connection, agent_id: str, link: Link, now: str) -> bool:
    """Insert or replace ``link``. True when its key is new."""
    if link.port is not None:
        port = port_rows.named(conn, agent_id, link.port)
        if port is None or port.mode != PORT_MODE:
            msg = f"you have no {PORT_MODE} port {link.port!r}: declare it first"
            raise HeaderError(BAD, msg)
    keys = {
        r[0]
        for r in conn.execute(
            "SELECT key FROM machine_header_links WHERE agent_id = ?", (agent_id,)
        )
    }
    if link.key not in keys and len(keys) >= MAX_LINKS:
        raise HeaderError(BAD, f"an agent has at most {MAX_LINKS} header links")
    conn.execute(
        "INSERT INTO machine_header_links (agent_id, key, label, icon, port, path,"
        " url, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (agent_id, key) DO UPDATE SET label = excluded.label,"
        " icon = excluded.icon, port = excluded.port, path = excluded.path,"
        " url = excluded.url, updated_at = excluded.updated_at",
        (
            agent_id,
            link.key,
            link.label,
            link.icon,
            link.port,
            link.path,
            link.url,
            now,
            now,
        ),
    )
    return link.key not in keys


class HeaderLinks:
    """The service of the header links. The channel changes them, and the
    management API reads them. The agent ID comes from the socket."""

    def __init__(self, db: Database, publish: Callable[[str, str], None] | None = None):
        self._db = db
        self._publish = publish
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        # The change times of each agent: the runaway limit.
        self._changes: dict[str, deque[float]] = {}

    async def get(self, agent_id: str) -> list[dict[str, Any]]:
        return await self._db.run(lambda c: read(c, agent_id))

    async def put(
        self, agent_id: str, key: str, body: Any
    ) -> tuple[bool, dict[str, Any]]:
        """Set one link. Return (created, the link). Raise ``HeaderError``."""
        link = parse(key, body)
        self._count(agent_id)
        now = self.now().isoformat(timespec="microseconds")

        def run(conn: sqlite3.Connection) -> tuple[bool, dict[str, Any]]:
            with transaction(conn):
                created = _save(conn, agent_id, link, now)
                rows = read(conn, agent_id)
            return created, next(r for r in rows if r["key"] == key)

        found = await self._db.run(run)
        self.changed(agent_id)
        return found

    async def delete(self, agent_id: str, key: str) -> bool:
        """Remove one link. False when there was none."""

        def run(conn: sqlite3.Connection) -> bool:
            with transaction(conn):
                done = conn.execute(
                    "DELETE FROM machine_header_links WHERE agent_id = ? AND key = ?",
                    (agent_id, key),
                )
            return done.rowcount > 0

        found = await self._db.run(run)
        if found:
            self.changed(agent_id)
        return found

    def changed(self, agent_id: str) -> None:
        """Tell the open pages of the agent that its links or its ports changed."""
        if self._publish is not None:
            self._publish(agent_id, "header")

    def _count(self, agent_id: str) -> None:
        stamp = self.now().timestamp()
        times = self._changes.setdefault(agent_id, deque())
        while times and stamp - times[0] >= 3600:  # noqa: PLR2004 - one hour
            times.popleft()
        if len(times) >= MAX_CHANGES_PER_HOUR:
            msg = f"{MAX_CHANGES_PER_HOUR} header link changes in one hour, the limit"
            raise HeaderError("rate_limited", msg)
        times.append(stamp)
