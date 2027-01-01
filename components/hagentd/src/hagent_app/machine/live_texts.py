"""The text of each open draft (TASK-310): the one place that owns it.

An agent sends the text of a draft several times each second. The database gets it only
each ``STORE_SECONDS`` and at the end (``messages.py``). The chat gets each new part as
an event.

Each change gives the text a new **revision**, a number. The agent names the revision
that it changes, and an event names the one that it follows. So a late or a missing part
shows at once, and the other side asks for the whole text. A restart of the app loses
the revisions, and the next ones are higher.

Each change of a draft holds the lock of its agent (``gate``). So nothing can change a
text between the last copy for the database and the end of the draft.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from hagent_app.redact import forms, scrub

# The longest time that a text is only in memory, while it grows.
STORE_SECONDS = 5.0
# The shortest time between two events of one draft.
EVENT_SECONDS = 0.1
# A text that ended keeps an end that is shorter: nearly always it is only a word.
LEAST_OF_ENDED = 4

# The agent ID and the data of the event.
type Grew = Callable[[str, Mapping[str, Any]], None]


def shown_text(text: str, secrets: Iterable[str], *, ended: bool = False) -> str:
    """The one form in which a text that is not complete leaves the app: with no known
    secret, and with no end that can become one. ``ended``: no more comes."""
    found = _forms(tuple(secrets))
    text = scrub(text, found)
    if not text:
        return text
    most = 0
    for form in found:
        # Only a start of the secret that ends as the text ends can fit.
        size = form.rfind(text[-1], 0, len(form) - 1) + 1
        while size > most:
            if text.endswith(form[:size]):
                most = size
                break
            size = form.rfind(text[-1], 0, size - 1) + 1
    if ended and most < LEAST_OF_ENDED:
        most = 0
    return text[: len(text) - most]


def text_for_reader(text: str, state: object, secrets: Iterable[str]) -> str:
    """The stored text of a message as a person gets it. The end of a draft, and of a
    draft that the app closed (``cut``), can be the start of a secret."""
    if state in {"draft", "cut"}:
        return shown_text(text, secrets, ended=state == "cut")
    return scrub(text, _forms(tuple(secrets)))


@lru_cache(maxsize=4)
def _forms(secrets: tuple[str, ...]) -> list[str]:
    """Each event needs them, and they change only with a setting."""
    return forms(secrets)


def _same(old: str, new: str) -> int:
    """The number of characters at the start that are equal."""
    if new.startswith(old):  # Nearly always: the text only grew.
        return len(old)
    pairs = enumerate(zip(old, new, strict=False))
    return next((i for i, (a, b) in pairs if a != b), len(new))


def units(text: str) -> int:
    """The length of ``text`` in a browser, which counts UTF-16 units."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


@dataclass(slots=True)
class Live:
    """``shown`` is the text of the last event, and ``shown_rev`` its revision."""

    agent_id: str
    text: str
    rev: int
    shown: str
    shown_rev: int
    stored_at: float
    sent_at: float = 0.0
    timer: asyncio.TimerHandle | None = None


class LiveTexts:
    """The open texts by message ID. Use it on the event-loop thread only."""

    def __init__(self, grew: Grew | None, secrets: Callable[[], Iterable[str]]) -> None:
        self._grew = grew
        self._secrets = secrets
        self._live: dict[str, Live] = {}
        self._gates: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.clock: Callable[[], float] = time.monotonic

    def gate(self, agent_id: str) -> asyncio.Lock:
        """Hold it for each change and each end of a draft of the agent."""
        return self._gates[agent_id]

    def get(self, agent_id: str, ident: str) -> Live | None:
        live = self._live.get(ident)
        return None if live is None or live.agent_id != agent_id else live

    def texts(self, agent_id: str) -> dict[str, str]:
        """A copy for the database thread."""
        return {i: x.text for i, x in self._live.items() if x.agent_id == agent_id}

    def for_reader(self, entry: dict[str, Any]) -> None:
        """Give a chat entry of a person the text that fits the events."""
        state = entry.get("state")
        if state not in {"draft", "cut"}:
            return
        live = self._live.get(entry["id"]) if state == "draft" else None
        if live is not None:
            entry["text"], entry["live"] = live.shown, live.shown_rev
        else:
            entry["text"] = text_for_reader(entry["text"], state, self._secrets())

    def put(self, agent_id: str, ident: str, text: str) -> Live:
        """The database has ``text`` for the draft."""
        live = self.get(agent_id, ident)
        if live is None:
            shown = shown_text(text, self._secrets())
            # Higher than each one from before a restart.
            rev = time.time_ns() // 1_000_000
            live = Live(agent_id, text, rev, shown, rev, self.clock())
            self._live[ident] = live
        elif live.text != text:
            self.grow(ident, text)
        live.stored_at = self.clock()
        return live

    def grow(self, ident: str, text: str) -> bool:
        """Take the new whole text. True when the database must get it now."""
        live = self._live[ident]
        live.text = text
        live.rev += 1
        if live.timer is None:
            wait = live.sent_at + EVENT_SECONDS - self.clock()
            if wait > 0:
                loop = asyncio.get_running_loop()
                live.timer = loop.call_later(wait, self._send, ident)
            else:
                self._send(ident)
        return self.clock() - live.stored_at >= STORE_SECONDS

    def _send(self, ident: str) -> None:
        live = self._live.get(ident)
        if live is None:
            return
        live.timer = None
        old, new = live.shown, shown_text(live.text, self._secrets())
        if new == old:
            return
        same = _same(old, new)
        data = {
            "message_id": ident,
            "after": live.shown_rev,
            "rev": live.rev,
            "from": units(new[:same]),
            "text": new[same:],
        }
        live.sent_at, live.shown, live.shown_rev = self.clock(), new, live.rev
        if self._grew is not None:
            self._grew(live.agent_id, data)

    def end(self, ident: str) -> None:
        live = self._live.pop(ident, None)
        if live is not None and live.timer is not None:
            live.timer.cancel()
