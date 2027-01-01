"""The text of the drafts that grow now (TASK-310), in memory.

An agent sends the text of a draft several times each second. The database gets it only
each ``STORE_SECONDS`` and at the end (``messages.py``). The chat gets each new part as
an event. A restart of the app loses at most the part since the last write: the agent
then sends its whole text again.

An event goes to a person, so it holds no secret that the app knows. A secret can
arrive in two parts. So the end of a text waits while it can be the start of one.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache

from hagent_app.redact import forms, scrub

# The longest time that a text is only in memory, while it grows.
STORE_SECONDS = 5.0
# The shortest time between two events of one draft.
EVENT_SECONDS = 0.1

# The agent ID, the message ID, the place of the part and the part.
type Grew = Callable[[str, str, int, str], None]


def shown_text(text: str, secrets: Iterable[str]) -> str:
    """``text`` with no known secret, and with no end that can become one."""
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
    return text[: len(text) - most]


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
class _Live:
    agent_id: str
    text: str
    stored_at: float
    shown: str
    sent_at: float = 0.0
    timer: asyncio.TimerHandle | None = None


class LiveTexts:
    """The growing texts by message ID. Use it on the event-loop thread only."""

    def __init__(self, grew: Grew | None, secrets: Callable[[], Iterable[str]]) -> None:
        self._grew = grew
        self._secrets = secrets
        self._live: dict[str, _Live] = {}
        self.clock: Callable[[], float] = time.monotonic

    def text(self, agent_id: str, ident: str) -> str | None:
        live = self._live.get(ident)
        return None if live is None or live.agent_id != agent_id else live.text

    def shown(self, ident: str) -> str | None:
        """The text as the events gave it."""
        live = self._live.get(ident)
        return None if live is None else live.shown

    def texts(self) -> dict[str, str]:
        """A copy for the database thread."""
        return {ident: live.text for ident, live in self._live.items()}

    def begin(self, agent_id: str, ident: str, text: str) -> None:
        """The stored ``text`` of a draft starts to grow here."""
        shown = shown_text(text, self._secrets())
        self._live[ident] = _Live(agent_id, text, self.clock(), shown)

    def grow(self, ident: str, text: str) -> bool:
        """Take the new whole text. True when the database must get it now."""
        live = self._live[ident]
        live.text = text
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
        same = _same(old, new)
        live.sent_at, live.shown = self.clock(), new
        if new != old and self._grew is not None:
            self._grew(live.agent_id, ident, units(new[:same]), new[same:])

    def forget(self, ident: str) -> None:
        live = self._live.pop(ident, None)
        if live is not None and live.timer is not None:
            live.timer.cancel()
