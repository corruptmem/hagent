"""The record of the model calls, in memory, and what the page shows of it.

The recorder (``recorder.py``) sends a call on and gives the record a copy. The copy
goes into a queue, and one thread reads the queue. So the record can be slow or have a
fault, and the call does not wait and does not fail. The queue has a limit: above it, a
call goes on with no complete copy, and the page tells it.

**The record keeps no header of a call**, so it keeps no key of a provider. A provider
can write the key into its answer, so two more rules apply. The record replaces each key
that the recorder saw (``mask.py``). It keeps no answer with the status 401 or 403,
because such an answer can have a part of the key.

It has only the standard library.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import queue
import re
import secrets
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from conversation import (
    Answer,
    Conversation,
    Fork,
    events_of,
    items_of,
    read_answer,
    texts_of,
)
from mask import Mask

LOG = logging.getLogger("playground.record")
# The bytes of all requests and answers that the record holds. The queue can have as
# many bytes again.
LIMIT_BYTES = 100 * 1024 * 1024
# A provider answer with one of these statuses can have a part of the key.
KEY_STATUSES = frozenset({401, 403})
NO_KEY = (
    "The provider refused the key or the access. The playground does not keep this"
    " answer, because it can have a part of the key."
)
UNREAD = "The playground could not read this answer. See the whole response."
SPLIT = (
    "This answer has the key of the provider in more than one part. The playground does"
    " not keep the answer as it was."
)
LOST = "The recorder had too much to do, so the record of this answer is not complete."
# The memory of one entry in the queue, with no data.
ENTRY_BYTES = 512
# The files that the page shows. A type of another kind stays text.
FILE = re.compile(r"data:(image/(?:png|jpeg|gif|webp)|application/pdf);base64,")

# The start of each prompt that an inbox item causes (``agentd/prompts.py``).
ITEM = re.compile(r"\[inbox item inbox-([0-9]{1,18});")
# The start of the quick check of a room (``agentd/check.py``).
CHECK = re.compile(r"The agent has the ID ([0-9a-f]{32})\.")
# The app adds it to each call of OpenRouter (``providers/service.py``).
SESSION = re.compile(r"hagent-([0-9a-f]{32})-")
UNKNOWN = "unknown"

type Json = dict[str, Any]


# ----------------------------------------------------------- the agent of a call


def prompts_of(request: Json) -> Iterable[str]:
    """The texts in the name of the user, the newest first."""
    for item in reversed(items_of(request)):
        if item.get("role") != "user":
            continue
        yield from reversed([*texts_of(item)])


class Agents:
    """It finds the agent of a call. A provider needs no such name, so a call has none.
    But the prompt of the default agent starts with the ID of its inbox item. The app
    has one row of numbers for the items of all agents, and its API gives the items of
    each agent. A program that an agent wrote can send any text, so this is no proof."""

    def __init__(self, app: str) -> None:
        self._app = app
        self._items: dict[int, str] = {}
        self.names: dict[str, str] = {}

    def of(self, request: Json) -> str:
        """The ID of an agent of the app, or ``UNKNOWN``."""
        if found := SESSION.match(str(request.get("session_id"))):
            return self._known(found[1])
        for text in prompts_of(request):
            if found := CHECK.match(text):
                return self._known(found[1])
            if found := ITEM.match(text):
                return self._owner(int(found[1])) or UNKNOWN
        return UNKNOWN

    def _known(self, agent: str) -> str:
        if agent not in self.names:
            self._read()
        # A program can invent an ID. It gets no place of its own.
        return agent if agent in self.names else UNKNOWN

    def _owner(self, item: int) -> str | None:
        if item not in self._items:
            self._read()
            for agent in self.names:
                path = f"agents/{agent}/machine/inbox?before=inbox-{item + 1}&limit=1"
                try:
                    found = self._get(path)["items"]
                except OSError:  # For example a deleted agent.
                    continue
                if any(i["id"] == f"inbox-{item}" for i in found):
                    self._items[item] = agent
        return self._items.get(item)

    def _read(self) -> None:
        # A deleted agent keeps its name here.
        for agent in self._get("agents")["agents"]:
            self.names[agent["id"]] = agent["name"]

    def _get(self, path: str) -> Any:
        with urllib.request.urlopen(f"{self._app}/api/{path}", timeout=3) as answer:  # noqa: S310 - the app of the playground
            return json.load(answer)


# --------------------------------------------------------------------- the record


@dataclass(slots=True)
class Call:
    """One model call. ``raw`` has the bytes of the answer."""

    model: str
    provider: str
    created_at: str
    started: float
    request: bytes
    raw: bytearray = field(default_factory=bytearray)
    status: int | None = None
    seconds: float | None = None
    usage: Json = field(default_factory=dict)

    @property
    def size(self) -> int:
        return len(self.request) + len(self.raw)


@dataclass(slots=True)
class Book:
    """The calls of one agent. ``changes`` counts what changed."""

    talk: Conversation = field(default_factory=Conversation)
    calls: dict[int, Call] = field(default_factory=dict)
    count: int = 0
    gone: int = 0
    changes: int = 0
    # The files of each fork: the name in the page -> the data.
    files: dict[int, dict[str, str]] = field(default_factory=dict)


class Tape:
    """The side of the recorder: one call. No method waits, and none can fail."""

    def __init__(self, record: Record) -> None:
        self._record = record
        self._place: tuple[str, int] | None = None
        self._started = self._lost = False

    def _put(self, size: int, work: Callable[[], None]) -> None:
        if not self._lost and not self._record.put(size, work):
            self._lost = True

    def start(self, provider: str, request: bytes, keys: frozenset[str]) -> None:
        at, started = datetime.now(UTC), time.monotonic()

        def work() -> None:
            self._place = self._record.start(provider, request, keys, at, started)

        self._put(len(request), work)
        self._started = not self._lost

    def status(self, status: int) -> None:
        self._put(0, lambda: self._record.status(self._place, status))

    def part(self, data: bytes) -> None:
        self._put(len(data), lambda: self._record.part(self._place, data))

    def end(self, error: str | None = None) -> None:
        """The queue always takes the end of a call that it has the start of."""
        if not self._started:
            return
        at, lost = time.monotonic(), self._lost
        self._record.put(
            0,
            lambda: self._record.end(self._place, at, LOST if lost else error, lost),
            always=True,
        )


class Record:
    """All calls. Its thread writes, and the page reads."""

    def __init__(
        self, find: Callable[[Json], str], names: dict[str, str], limit: int
    ) -> None:
        self._find, self._names, self._limit = find, names, limit
        self._ident = secrets.token_hex(4)  # The page sees a new start.
        self._lock = threading.Lock()
        self._mask = Mask()
        self._books: dict[str, Book] = {}
        self._newest = UNKNOWN
        self._order: deque[tuple[str, int]] = deque()
        self._size = 0
        self._faults = 0
        self._queue: queue.SimpleQueue[tuple[int, Callable[[], None]]] = (
            queue.SimpleQueue()
        )
        # The bytes in the queue. The recorder never holds this lock for long, so a call
        # does not wait for the lock of the record.
        self._waiting = 0
        self._count = threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    def tape(self) -> Tape:
        return Tape(self)

    def put(self, size: int, work: Callable[[], None], *, always: bool = False) -> bool:
        """Give work to the thread. ``False``: the queue is full. This is a fault."""
        size += ENTRY_BYTES
        with self._count:
            if not always and self._waiting + size > self._limit:
                self._faults += 1
                return False
            self._waiting += size
        self._queue.put((size, work))
        return True

    def _fault(self, what: str, err: Exception) -> None:
        # Only the kind: the text of an error can have a part of the call.
        LOG.warning("%s: %s", what, type(err).__name__)
        with self._count:
            self._faults += 1

    def _run(self) -> None:
        while True:
            size, work = self._queue.get()
            try:
                work()
            except Exception as err:
                self._fault("a fault of the record", err)
            del work  # It has the data.
            with self._count:
                self._waiting -= size

    # ------------------------------------------------------------- one call

    def start(
        self,
        provider: str,
        request: bytes,
        keys: frozenset[str],
        at: datetime,
        started: float,
    ) -> tuple[str, int]:
        self._mask.learn(keys)
        request = self._mask.data(request)
        body = json.loads(request)
        try:
            agent = self._find(body)
        except Exception as err:
            LOG.warning("no agent for a call: %s", type(err).__name__)
            agent = UNKNOWN
        with self._lock:
            book = self._books.setdefault(agent, Book())
            number = book.count
            model = str(body.get("model"))
            time_ = at.isoformat(timespec="seconds")
            book.calls[number] = Call(model, provider, time_, started, request)
            book.count += 1
            book.changes += 1
            self._newest = agent
            self._order.append((agent, number))
            self._grow(len(request))
            if number in book.calls:
                try:
                    book.talk.start(number, body)
                except Exception as err:
                    self._fault("no known form of a request", err)
        return agent, number

    def _call(self, place: tuple[str, int] | None) -> tuple[Book, Call] | None:
        """The call, or ``None`` when its start had a fault or it is gone."""
        if place is None or place[1] not in self._books[place[0]].calls:
            return None
        book = self._books[place[0]]
        book.changes += 1
        return book, book.calls[place[1]]

    def status(self, place: tuple[str, int] | None, status: int) -> None:
        with self._lock:
            if found := self._call(place):
                found[1].status = status

    def part(self, place: tuple[str, int] | None, data: bytes) -> None:
        with self._lock:
            found = self._call(place)
            if not found or found[1].status in KEY_STATUSES:
                return
            raw = found[1].raw
            before = len(raw)
            raw += data
            # A key can be in this part and the ones before it.
            first = max(0, before - self._mask.reach)
            raw[first:] = self._mask.data(bytes(raw[first:]))
            self._grow(len(raw) - before)

    def end(
        self,
        place: tuple[str, int] | None,
        at: float,
        error: str | None,
        lost: bool = False,
    ) -> None:
        with self._lock:
            found = self._call(place)
            if not found or place is None:
                return
            book, call = found
            call.seconds = round(at - call.started, 1)
            answer = self._answer(call, part=error is not None)
            answer.complete = answer.complete and not lost
            answer.error = error if lost else answer.error or error
            call.usage = answer.usage
            book.talk.end(place[1], answer)
            if call.status not in KEY_STATUSES:
                raw = self._shown(call, part=not answer.complete).encode()
                before, call.raw = len(call.raw), bytearray(raw)
                self._grow(len(raw) - before)

    def _answer(self, call: Call, *, part: bool) -> Answer:
        """The answer until now, with no key. A form that the program does not know is
        no fault of the call: the page still has the whole answer."""
        if call.status in KEY_STATUSES:
            return Answer(error=NO_KEY)
        try:
            found = read_answer(call.raw.decode(errors="replace"), call.status or 200)
        except Exception as err:
            LOG.warning("no known form of an answer: %s", type(err).__name__)
            return Answer(error=UNREAD)
        part = part or not found.complete
        found.items = self._mask.value(found.items, part=part)
        found.error = self._mask.value(found.error, part=part)
        usage = self._mask.value(found.usage)
        found.usage = usage if isinstance(usage, dict) else {}
        return found

    def _shown(self, call: Call, *, part: bool) -> str:
        """The answer as it was, with no key."""
        if call.status in KEY_STATUSES:
            return ""
        text = call.raw.decode(errors="replace")
        events = events_of(text)
        if events and part:
            # The last line is no event yet, so ``split`` cannot look at it.
            text = text[: max(text.rfind("\n"), text.rfind("\r")) + 1]
        if self._mask.split(events, part=part):
            return SPLIT
        return self._mask.text(text, part=part)

    def _grow(self, size: int) -> None:
        """Count new bytes, and drop the oldest calls above the limit."""
        self._size += size
        while self._size > self._limit and self._order:
            agent, number = self._order.popleft()
            book = self._books[agent]
            self._size -= book.calls.pop(number).size
            book.talk.drop(number)
            book.files = {
                n: files for n, files in book.files.items() if n in book.talk.forks
            }
            book.gone += 1
            book.changes += 1

    # ------------------------------------------------------------- the page

    def state(self, agent: str | None, fork: int | None, seen: str) -> bytes:
        """The state of the page, as JSON. ``chat`` is absent when the page already has
        the version ``seen``. With no agent, it is the one of the newest call."""
        with self._lock:
            agent = agent or self._newest
            book = self._books.get(agent) or Book()
            talk = book.talk
            shown = talk.current if fork is None else talk.forks.get(fork)
            version = json.dumps(
                [self._ident, agent, shown and shown.number, book.changes]
            )
            state: Json = {
                "agent": agent,
                "agents": [
                    {
                        "id": ident,
                        "name": self._names.get(ident),
                        "calls": found.count,
                        "tokens": sum(tokens(c.usage) for c in found.calls.values()),
                        "gone": found.gone,
                        "live": any(c.seconds is None for c in found.calls.values()),
                    }
                    for ident, found in self._books.items()
                ],
                "forks": [
                    {
                        "number": f.number,
                        "calls": sum(r["type"] == "call" for r in f.rows),
                        "text": title_of(f),
                    }
                    for f in talk.forks.values()
                ],
                "faults": self._faults,
                "limit": self._limit,
                "version": version,
            }
            if version != seen:
                state["chat"] = None
                if shown:
                    files = book.files.setdefault(shown.number, {})
                    place = f"/api/files/{agent}/{shown.number}"
                    state["chat"] = light(self._chat(book, shown), files, place)
            return json.dumps(state).encode()

    def _chat(self, book: Book, fork: Fork) -> Json:
        """One fork, with the facts of each call."""
        rows = []
        for row in fork.rows:
            call = book.calls.get(row["number"]) if row["type"] == "call" else None
            if call is not None:
                facts = {
                    k: getattr(call, k)
                    for k in (
                        "model",
                        "provider",
                        "created_at",
                        "status",
                        "usage",
                        "seconds",
                    )
                }
                if call.seconds is None:  # The answer still arrives.
                    facts["output"] = self._answer(call, part=True).items
                rows.append(row | facts)
            else:
                rows.append(row)
        forks = book.talk.forks
        return {
            "number": fork.number,
            "parent": fork.parent,
            "parent_gone": fork.parent is not None and fork.parent not in forks,
            "why": fork.why,
            "head": fork.head,
            "rows": rows,
            "children": [
                {"number": f.number, "why": f.why}
                for f in forks.values()
                if f.parent == fork.number
            ],
        }

    def file(self, agent: str, fork: int, name: str) -> tuple[str, bytes] | None:
        """The type and the data of a file that the page shows."""
        with self._lock:
            book = self._books.get(agent)
            value = book.files.get(fork, {}).get(name, "") if book else ""
        found = FILE.match(value)
        return found and (found[1], base64.b64decode(value[found.end() :]))

    def whole(self, agent: str, number: int) -> Json | None:
        """The request and the answer of one call, as they were."""
        with self._lock:
            book = self._books.get(agent)
            call = book.calls.get(number) if book else None
            if call is None:
                return None
            request = call.request.decode(errors="replace")
            if call.seconds is None:
                return {"request": request, "response": self._shown(call, part=True)}
            return {"request": request, "response": call.raw.decode(errors="replace")}


def light(value: Any, files: dict[str, str], place: str) -> Any:
    """``value`` with the address of each file in place of its data: the page gets its
    state again and again. The addresses start with ``place``, and ``files`` gets the
    data."""
    if isinstance(value, list):
        return [light(v, files, place) for v in value]
    if isinstance(value, dict):
        if value.get("type") == "base64" and isinstance(value.get("data"), str):
            data = f"data:{value.get('media_type')};base64,{value['data']}"
            return value | {"data": light(data, files, place)}
        return {k: light(v, files, place) for k, v in value.items()}
    if isinstance(value, str) and FILE.match(value):
        name = hashlib.sha256(value.encode()).hexdigest()[:16]
        files.setdefault(name, value)
        return f"{place}/{name}"
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)  # Python reads it, but it is no JSON for the browser.
    return value


def tokens(usage: Json) -> int:
    """The tokens of a call. A provider can send any value: then the count is 0."""

    def number(*names: str) -> int:
        found = next((usage[n] for n in names if usage.get(n) is not None), 0)
        good = isinstance(found, int | float) and math.isfinite(found)
        return int(found) if good else 0

    return number("input_tokens", "prompt_tokens") + number(
        "output_tokens", "completion_tokens"
    )


def title_of(fork: Fork) -> str:
    """The start of the first prompt, with no line about its inbox item."""
    for row in fork.rows:
        item = row.get("item") or {}
        for text in texts_of(item) if item.get("role") == "user" else ():
            if CHECK.match(text):
                return "The quick check of a room"
            lines = [x for x in text.splitlines() if x and not x.startswith("[")]
            if lines:
                return lines[0][:60]
    return ""
