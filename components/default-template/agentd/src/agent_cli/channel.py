"""The connection of the agent to hagent: the client of the channel.

Only the agent uses it: for the inbox, its answers and its steps. The model and
each other program of the machine use ``/hagent/bin/hagent-cli``.

The channel knows the machine from its socket, so the calls carry no key.
The client is synchronous and safe for threads. Async code runs a call with
``asyncio.to_thread``, which keeps the trace context.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Self

import httpx2

from agent_cli.trace import traceparent

SOCKET = "/hagent/ipc/hagent.sock"
# The limits of the channel for a message.
MAX_STEP = 200
DEFAULT_LEASE = 600
_TIMEOUT = 30.0
_UPLOAD = 120.0
_SERVER_ERROR = 500
# The items of a room: a mention of this agent, and other new messages.
ROOM_KINDS = frozenset({"room", "room_news"})


class ChannelError(Exception):
    """A refusal of the channel. ``code`` is the hagent error code.
    Act on the code, not on the text."""

    def __init__(self, code: str, message: str, status: int | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status


class ChannelUnavailableError(ChannelError):
    """The channel did not answer, or it failed. A later call can work."""


def one_line(text: str, limit: int) -> str:
    """``text`` on one line, cut to ``limit`` characters."""
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


@dataclass(frozen=True, slots=True)
class Message:
    """A message of the chat. ``raw`` holds each field of the channel."""

    id: str
    state: str
    raw: Mapping[str, Any]


# The kind of a prompt of the command line. The app does not have it.
PROMPT = "prompt"


@dataclass(frozen=True, slots=True)
class Item:
    """One inbox item. The reader owns it until its lease
    ends. An item with no ack comes back."""

    id: str
    kind: str
    cause: str
    cause_text: str
    created_at: str
    attempt: int
    deadline: str | None
    traceparent: str | None
    data: Mapping[str, Any]
    channel: Channel = field(repr=False, compare=False)
    # The item as the app gave it.
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def prompt(
        cls,
        text: str,
        channel: Channel,
        *,
        ident: str = PROMPT,
        traceparent: str | None = None,
    ) -> Self:
        """A prompt of the command line, in the form of an item. The app does not know
        its ID."""
        now = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
        raw = {
            "id": ident,
            "kind": PROMPT,
            "created_at": now,
            "traceparent": traceparent,
            "data": {"text": text},
        }
        return cls.of(raw, channel)

    @classmethod
    def of(cls, raw: Mapping[str, Any], channel: Channel) -> Self:
        return cls(
            id=str(raw["id"]),
            kind=str(raw["kind"]),
            cause=str(raw.get("cause") or raw["kind"]),
            cause_text=str(raw.get("cause_text") or ""),
            created_at=str(raw["created_at"]),
            attempt=int(raw.get("attempt") or 1),
            deadline=raw.get("deadline"),
            traceparent=raw.get("traceparent"),
            data=raw.get("data") or {},
            channel=channel,
            raw=raw,
        )

    @property
    def room(self) -> str:
        """The room of an item of ``ROOM_KINDS``, else an empty text."""
        room = self.data.get("room") if self.kind in ROOM_KINDS else None
        return str(room.get("id") or "") if isinstance(room, Mapping) else ""

    @property
    def from_person(self) -> bool:
        """True when a person wrote a ``room`` item. The app sets the kind of the
        sender. Each other value is not a person."""
        sender = self.data.get("sender")
        return (
            self.kind == "room"
            and isinstance(sender, Mapping)
            and sender.get("kind") == "person"
        )

    @property
    def count(self) -> int:
        """How many triggers, events or messages the app merged into the item."""
        return int(self.data.get("count") or 1)

    def ack(self) -> None:
        """End the item. Raise ``ChannelError`` when the channel refuses."""
        self.channel.ack(self.id)

    def result(self, value: Any) -> None:
        """End an ``invocation`` item with its result."""
        self.channel.result(self.id, value)


@dataclass(slots=True)
class Draft:
    """A message that grows in the chat until ``finish``. ``can_split`` is false with
    an older app, which does not know ``interim``, and ``live`` with one that does not
    know ``grow``."""

    id: str
    channel: Channel = field(repr=False)
    can_split: bool = False
    live: bool = False
    # The text that the app has, and its revision.
    sent: str = field(default="", repr=False)
    rev: int = field(default=0, repr=False)

    def grow(self, text: str) -> None:
        """Send only the new part of ``text``."""
        start = len(self.sent) if text.startswith(self.sent) else 0
        try:
            self._live(start, text[start:])
        except ChannelError as err:
            if err.code != "conflict":
                raise
            # A response got lost, or the app started again. So send the whole text.
            found = self.channel.message(self.id)
            if found.state != "draft":
                raise
            self.rev = int(found.raw.get("live") or 0)
            self._live(0, text)
        self.sent = text

    def _live(self, start: int, part: str) -> None:
        body = {"live": {"rev": self.rev, "from": start, "text": part}}
        answer = self.channel.call("PATCH", f"/messages/{self.id}", body)
        self.rev = int(answer["live"])

    def replace(self, text: str) -> None:
        """Send the whole text. A repeated call changes nothing."""
        self.channel.patch(self.id, {"text": text})

    def finish(
        self,
        text: str | None = None,
        *,
        answers: bool = True,
        interim: bool = False,
        files: Sequence[str] = (),
    ) -> Message:
        """Make the message final. Without ``answers``, it does not answer its item any
        more: an interim message, or a message before the end of the work. An app
        knows the second one when ``GET /self`` has ``early_replies``."""
        body: dict[str, Any] = {"final": True}
        if files:
            body["attachments"] = list(files)
        if interim:
            body["interim"] = True
        elif not answers:
            body["in_reply_to"] = None
        if text is not None:
            body["text"] = text
        return self.channel.patch(self.id, body)


def _without_none(body: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if v is not None}


def _send_trace(request: httpx2.Request) -> None:
    value = traceparent()
    if value is not None and "traceparent" not in request.headers:
        request.headers["traceparent"] = value


def _save(response: httpx2.Response, file: IO[bytes], limit: int, end: float) -> None:
    if not response.is_success:
        status = response.status_code
        raise ChannelError(f"http_{status}", "no file", status)
    size = 0
    for part in response.iter_bytes():
        size += len(part)
        if size > limit:
            raise ChannelError("too_large", f"more than {limit} bytes")
        if time.monotonic() > end:
            raise ChannelUnavailableError("timeout", "the file took too long")
        file.write(part)


def default_socket() -> str:
    """The channel socket: ``HAGENT_SOCKET``, else ``SOCKET``."""
    return os.environ.get("HAGENT_SOCKET") or SOCKET


class Channel:
    """The channel of this machine. Each call sends the trace context."""

    def __init__(
        self,
        socket: str | None = None,
        *,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        # True until a draft shows that the app is an older one (``Draft.live``).
        self.live = True
        path = socket or default_socket()
        self.http = httpx2.Client(
            transport=transport or httpx2.HTTPTransport(uds=path),
            base_url="http://hagent",
            timeout=_TIMEOUT,
            event_hooks={"request": [_send_trace]},
        )

    def call(  # noqa: PLR0913 - the parts of a request
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        params: Mapping[str, Any] | None = None,
        content: bytes | None = None,
        timeout: float = _TIMEOUT,
    ) -> Any:
        """One call of a hagent route, with a JSON ``body`` or with ``content``. Return
        the JSON of the answer."""
        try:
            response = self.http.request(
                method,
                path,
                json=body,
                content=content,
                params=params,
                timeout=timeout,
            )
        except httpx2.TransportError as err:
            msg = f"{method} {path}: {err or type(err).__name__}"
            raise ChannelUnavailableError("unavailable", msg) from err
        try:
            data = response.json() if response.content else None
        except ValueError:
            data = None
        if response.is_success:
            return data
        error = data.get("error") if isinstance(data, Mapping) else None
        error = error if isinstance(error, Mapping) else {}
        status = response.status_code
        kind = ChannelUnavailableError if status >= _SERVER_ERROR else ChannelError
        raise kind(
            str(error.get("code") or f"http_{status}"),
            str(error.get("message") or response.text[:500]),
            status,
        )

    def download(self, path: str, target: Path, *, limit: int, end: float) -> None:
        """Save the file of the route ``path`` as the new private file ``target``.
        Stop above ``limit`` bytes and at the time ``end`` (``time.monotonic``). No
        part of the file stays after a failure."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        try:
            with (
                os.fdopen(os.open(target, flags, 0o600), "wb") as file,
                self.http.stream("GET", path) as response,
            ):
                _save(response, file, limit, end)
        except BaseException as err:
            target.unlink(missing_ok=True)
            if isinstance(err, httpx2.TransportError):
                msg = f"GET {path}: {err or type(err).__name__}"
                raise ChannelUnavailableError("unavailable", msg) from err
            raise

    def facts(self) -> dict[str, Any]:
        """``GET /self``."""
        data = self.call("GET", "/self")
        if not isinstance(data, dict):
            raise ChannelUnavailableError("unavailable", "GET /self gave no object")
        return data

    def budget(self) -> Mapping[str, Any]:
        """The budget now: ``daily_usd`` and ``spent_today_usd``. An older app sends all
        facts, which can take a second."""
        data = self.call("GET", "/self", params={"only": "budget"})
        budget = data.get("budget") if isinstance(data, dict) else None
        return budget if isinstance(budget, Mapping) else {}

    # ---------------------------------------------------------- messages

    def _message(self, body: Mapping[str, Any]) -> Message:
        return self._to_message(self.call("POST", "/messages", _without_none(body)))

    @staticmethod
    def _to_message(data: Any) -> Message:
        return Message(str(data["id"]), str(data["state"]), data)

    def post(  # noqa: PLR0913 - the fields of a message
        self,
        text: str,
        *,
        in_reply_to: str | None = None,
        started_by: str | None = None,
        key: str | None = None,
        interim: bool = False,
        files: Sequence[str] = (),
    ) -> Message:
        """Post a final message with ``files``, the IDs of uploaded files. A second post
        with the same ``key`` gives the first message, also when it is still a draft.
        ``interim``: a text before more work, which never counts as unread. An older app
        ignores it."""
        return self._message(
            {
                "text": text,
                "in_reply_to": in_reply_to,
                "started_by": started_by,
                "key": key,
                "interim": interim or None,
                "attachments": list(files) or None,
            }
        )

    def upload(self, name: str, content: bytes) -> dict[str, Any]:
        """Store a file for one message. Return its reference, with the ``id`` and the
        ``content_type`` that the app found."""
        params = {"name": name}
        return dict(
            self.call("POST", "/files", params=params, content=content, timeout=_UPLOAD)
        )

    def draft(
        self,
        text: str = "",
        *,
        in_reply_to: str | None = None,
        started_by: str | None = None,
        key: str | None = None,
    ) -> Draft:
        found = self._message(
            {
                "text": text,
                "draft": True,
                "in_reply_to": in_reply_to,
                "started_by": started_by,
                "key": key,
            }
        )
        return self.draft_of(found)

    def draft_of(self, message: Message) -> Draft:
        """The draft that ``message`` is."""
        raw = message.raw
        text, rev = str(raw.get("text") or ""), int(raw.get("live") or 0)
        return Draft(message.id, self, "interim" in raw, "live" in raw, text, rev)

    def step(self, summary: str, *, started_by: str | None = None) -> Message:
        return self._message(
            {
                "kind": "step",
                "text": one_line(summary, MAX_STEP),
                "started_by": started_by,
            }
        )

    def patch(self, message_id: str, body: Mapping[str, Any]) -> Message:
        return self._to_message(self.call("PATCH", f"/messages/{message_id}", body))

    def answer_with(self, message_id: str, item_id: str) -> Message:
        """Name a final message of the turn of ``item_id`` as the answer to it."""
        return self.patch(message_id, {"in_reply_to": item_id})

    def message(self, message_id: str) -> Message:
        return self._to_message(self.call("GET", f"/messages/{message_id}"))

    def messages(
        self, after: str | None = None, limit: int = 200
    ) -> tuple[list[Message], str | None]:
        """One page of the chat, oldest first, and the ``after`` of the next
        page. ``after`` is the ID of a message or of an inbox item."""
        params = _without_none({"after": after, "limit": limit})
        data = self.call("GET", "/messages", params=params)
        return [self._to_message(m) for m in data["messages"]], data.get("next")

    def reply_to(self, item_id: str) -> Message | None:
        """The final message of this agent that answers the inbox item
        ``item_id``. Use it before a second post: the channel can have taken
        the first one although its response got lost."""
        for message in self.texts_after(item_id):
            if message.raw.get("in_reply_to") == item_id and message.state == "final":
                return message
        return None

    def texts_after(self, item_id: str) -> Iterator[Message]:
        """Each text of this agent in the chat after the inbox item, oldest first."""
        after: str | None = item_id
        while after is not None:
            found, after = self.messages(after)
            for message in found:
                raw = message.raw
                if raw.get("role") == "agent" and raw.get("kind") == "text":
                    yield message

    def options(self) -> tuple[list[dict[str, Any]], int]:
        """The options of the message box that this agent declared, with their
        version."""
        found = self.call("GET", "/messages/options")
        return list(found["options"]), int(found["version"])

    def set_options(self, options: Sequence[Mapping[str, Any]], version: int) -> None:
        """Replace the options of the message box. ``conflict``: they changed after
        ``version``. An older app does not read the version."""
        self.call(
            "PUT",
            "/messages/options",
            {"options": list(options)},
            params={"if_version": version},
        )

    # ------------------------------------------------------------- rooms

    def hear_rooms(self) -> None:
        """Say that this program knows the item ``room_news``."""
        self.call("PUT", "/rooms/hearing", {"hears": True})

    def room(self, room_id: str) -> dict[str, Any]:
        """One room with its members."""
        return dict(self.call("GET", f"/rooms/{room_id}"))

    def room_after(self, room_id: str, after: int) -> Iterator[Mapping[str, Any]]:
        """Each message of a room after the message ``after``, oldest first."""
        start: int | None = after
        while start is not None:
            page = self.room_messages(room_id, after=start)
            yield from page["messages"]
            start = page.get("after")

    def room_messages(
        self, room_id: str, *, after: int | None = None, limit: int = 200
    ) -> dict[str, Any]:
        """One page of a room, oldest first: the newest one, or the one after the
        message ``after``."""
        params = _without_none({"after": after, "limit": limit})
        data = self.call("GET", f"/rooms/{room_id}/messages", params=params)
        return dict(data)

    def room_post(self, room_id: str, text: str) -> None:
        """Post a message that mentions nobody."""
        self.call("POST", f"/rooms/{room_id}/messages", {"text": text})

    def in_room(self, room_id: str, after: int, text: str) -> bool:
        """True when this agent posted ``text`` after the message ``after``."""
        own = self.facts().get("agent_id")
        return any(
            (m["sender"]["kind"], m["sender"]["id"], m["text"]) == ("agent", own, text)
            for m in self.room_after(room_id, after)
        )

    # ------------------------------------------------------------- inbox

    def read(
        self,
        wait: int = 0,
        limit: int = 20,
        lease: int = DEFAULT_LEASE,
        *,
        kind: str | None = None,
        inbox: str | None = None,
    ) -> list[Item]:
        """Lease the oldest items. Wait at most ``wait`` seconds for one."""
        data = self.call(
            "GET",
            "/inbox",
            params=_without_none(
                {
                    "wait": wait,
                    "limit": limit,
                    "lease": lease,
                    "kind": kind,
                    "inbox": inbox,
                }
            ),
            timeout=wait + _TIMEOUT,
        )
        return [Item.of(i, self) for i in data["items"]]

    def item(self, item_id: str) -> dict[str, Any]:
        """The item as the app has it now, in any state."""
        return dict(self.call("GET", f"/inbox/{item_id}"))

    def add(self, body: Mapping[str, Any]) -> None:
        """Add an item to an inbox of this agent."""
        self.call("POST", "/inbox/items", body)

    def ack(self, item_id: str) -> None:
        data = self.call("POST", "/inbox/ack", {"ids": [item_id]})
        for refused in data.get("refused") or ():
            raise ChannelError(
                str(refused.get("code") or "conflict"),
                f"{item_id} is {refused.get('state')}",
            )
        if item_id in (data.get("not_found") or ()):
            raise ChannelError("not_found", f"no inbox item {item_id}")

    def result(self, item_id: str, value: Any) -> None:
        self.call("POST", f"/inbox/{item_id}/result", {"result": value})

    def renew(self, item_id: str, seconds: int = DEFAULT_LEASE) -> None:
        self.call("POST", f"/inbox/{item_id}/lease", {"seconds": seconds})
