"""The client of the channel (design-machine sections 4, 5.7 and 5.10).

The channel knows the machine from its socket, so the calls carry no key.
The client is synchronous and safe for threads. Async code runs a call with
``asyncio.to_thread``, which keeps the trace context.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx2

from hagent_machine.trace import traceparent

SOCKET = "/hagent/ipc/hagent.sock"
# The socket of the layout before TASK-256. A machine of an older image uses
# it until its next start. Remove it when no machine has the old layout.
OLD_SOCKET = "/run/hagent/hagent.sock"
# The limits of sections 5.7.1 and 5.7.3.
MAX_TITLE = 120
MAX_STEP = 200
MAX_LABEL = 80
# The channel waits at most 60 s for an item.
MAX_WAIT = 60
DEFAULT_LEASE = 600
_TIMEOUT = 30.0
_SERVER_ERROR = 500

type Notify = Literal["normal", "critical"]
# A choice is its label, or a pair of an ID and a label.
type Choice = str | tuple[str, str]


class ChannelError(Exception):
    """A refusal of the channel. ``code`` is the hagent code of section 4.2.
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
    """A message of the chat. ``raw`` holds each field of section 5.7.1."""

    id: str
    state: str
    raw: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Request:
    """A harness request. ``raw`` holds each field of section 5.10."""

    id: str
    state: str
    raw: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Item:
    """One inbox item (section 5.7.6). The reader owns it until its lease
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

    def ack(self) -> None:
        """End the item. Raise ``ChannelError`` when the channel refuses."""
        self.channel.ack(self.id)

    def result(self, value: Any) -> None:
        """End an ``invocation`` item with its result."""
        self.channel.result(self.id, value)

    def renew(self, seconds: int = DEFAULT_LEASE) -> None:
        """Start the lease again. A long turn calls this."""
        self.channel.renew(self.id, seconds)


@dataclass(slots=True)
class Draft:
    """A message that grows in the chat until ``finish``."""

    id: str
    channel: Channel = field(repr=False)

    def append(self, text: str) -> None:
        self.channel.patch(self.id, {"append": text})

    def replace(self, text: str) -> None:
        """Send the whole text. A repeated call changes nothing."""
        self.channel.patch(self.id, {"text": text})

    def finish(self, text: str | None = None, **fields: Any) -> Message:
        """Make the message final. ``fields`` can hold ``title``, ``pin``,
        ``choices``, ``expires_at`` and ``notify``."""
        body = {**fields, "final": True}
        if text is not None:
            body["text"] = text
        return self.channel.patch(self.id, body)


def _without_none(body: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if v is not None}


def _send_trace(request: httpx2.Request) -> None:
    value = traceparent()
    if value is not None and "traceparent" not in request.headers:
        request.headers["traceparent"] = value


def _choices(choices: Sequence[Choice]) -> list[dict[str, str]]:
    pairs = [
        (f"choice-{n}", choice) if isinstance(choice, str) else choice
        for n, choice in enumerate(choices, 1)
    ]
    return [{"id": i, "label": one_line(label, MAX_LABEL)} for i, label in pairs]


def _parts(names: Sequence[str]) -> dict[str, list[str]]:
    """Entity IDs and domains. ``light.hall`` is an entity. ``light`` and
    ``light.*`` are the domain ``light``."""
    domains = [n.removesuffix(".*") for n in names if "." not in n or n.endswith(".*")]
    entities = [n for n in names if "." in n and not n.endswith(".*")]
    return {"entities": entities, "domains": domains}


def default_socket() -> str:
    """The channel socket: ``HAGENT_SOCKET``, else ``SOCKET``, or
    ``OLD_SOCKET`` in a machine of the old layout."""
    found = os.environ.get("HAGENT_SOCKET")
    if found:
        return found
    if not os.path.exists(SOCKET) and os.path.exists(OLD_SOCKET):  # noqa: PTH110
        return OLD_SOCKET
    return SOCKET


class Channel:
    """The channel of this machine. ``http`` is the client under it: use it
    for each route that has no method here. It sends the trace context."""

    def __init__(
        self,
        socket: str | None = None,
        *,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        path = socket or default_socket()
        self.http = httpx2.Client(
            transport=transport or httpx2.HTTPTransport(uds=path),
            base_url="http://hagent",
            timeout=_TIMEOUT,
            event_hooks={"request": [_send_trace]},
        )

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        params: Mapping[str, Any] | None = None,
        timeout: float = _TIMEOUT,
    ) -> Any:
        """One call of a hagent route. Return the JSON of the answer."""
        try:
            response = self.http.request(
                method, path, json=body, params=params, timeout=timeout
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

    def facts(self) -> dict[str, Any]:
        """``GET /self``."""
        data = self.call("GET", "/self")
        if not isinstance(data, dict):
            raise ChannelUnavailableError("unavailable", "GET /self gave no object")
        return data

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
        pin: bool = False,
        title: str | None = None,
        notify: Notify | None = None,
    ) -> Message:
        if title is None and (pin or notify is not None):
            title = text
        return self._message(
            {
                "text": text,
                "in_reply_to": in_reply_to,
                "started_by": started_by,
                "pin": pin or None,
                "title": None if title is None else one_line(title, MAX_TITLE),
                "notify": notify,
            }
        )

    def draft(
        self,
        text: str = "",
        *,
        in_reply_to: str | None = None,
        started_by: str | None = None,
    ) -> Draft:
        found = self._message(
            {
                "text": text,
                "draft": True,
                "in_reply_to": in_reply_to,
                "started_by": started_by,
            }
        )
        return Draft(found.id, self)

    def step(self, summary: str, *, started_by: str | None = None) -> Message:
        return self._message(
            {
                "kind": "step",
                "text": one_line(summary, MAX_STEP),
                "started_by": started_by,
            }
        )

    def ask(  # noqa: PLR0913 - the fields of a question
        self,
        text: str,
        choices: Sequence[Choice],
        *,
        title: str | None = None,
        expires_at: str | None = None,
        notify: Notify | None = None,
        started_by: str | None = None,
    ) -> Message:
        return self._message(
            {
                "text": text,
                "title": one_line(title or text, MAX_TITLE),
                "choices": _choices(choices),
                "expires_at": expires_at,
                "notify": notify,
                "started_by": started_by,
            }
        )

    def patch(self, message_id: str, body: Mapping[str, Any]) -> Message:
        return self._to_message(self.call("PATCH", f"/messages/{message_id}", body))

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
        after: str | None = item_id
        while after is not None:
            found, after = self.messages(after)
            for message in found:
                raw = message.raw
                if (
                    raw.get("in_reply_to") == item_id
                    and raw.get("role") == "agent"
                    and raw.get("kind") == "text"
                    and message.state == "final"
                ):
                    return message
        return None

    # ------------------------------------------------------------- inbox

    def read(
        self, wait: int = 0, limit: int = 20, lease: int = DEFAULT_LEASE
    ) -> list[Item]:
        """Lease the oldest items. Wait at most ``wait`` seconds for one."""
        data = self.call(
            "GET",
            "/inbox",
            params={"wait": wait, "limit": limit, "lease": lease},
            timeout=wait + _TIMEOUT,
        )
        return [
            Item(
                id=str(i["id"]),
                kind=str(i["kind"]),
                cause=str(i["cause"]),
                cause_text=str(i.get("cause_text") or ""),
                created_at=str(i["created_at"]),
                attempt=int(i.get("attempt") or 1),
                deadline=i.get("deadline"),
                traceparent=i.get("traceparent"),
                data=i.get("data") or {},
                channel=self,
            )
            for i in data["items"]
        ]

    def inbox(self, wait: int = MAX_WAIT) -> Iterator[Item]:
        while True:
            yield from self.read(wait=wait, limit=1)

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

    # ---------------------------------------------------------- requests

    def request_ha_scope(
        self,
        reason: str,
        *,
        read: Sequence[str] = (),
        control: Sequence[str] = (),
        services: Sequence[str] = (),
        any_service: bool = False,
    ) -> Request:
        """``read`` and ``control`` hold entity IDs (``light.hall``) and
        domains (``light``). ``services`` holds exact service names. A
        grant gives exactly these parts. A control target needs a service:
        name it, or ask for ``any_service`` (each service that is not
        indirect)."""
        data = self.call(
            "POST",
            "/requests",
            {
                "kind": "ha_scope",
                "reason": reason,
                "ha": {
                    "read": _parts(read),
                    "control": _parts(control),
                    "services": {"any": any_service, "allow": list(services)},
                },
            },
        )
        return Request(str(data["id"]), str(data["state"]), data)
