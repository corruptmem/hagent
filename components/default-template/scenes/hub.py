"""The stand-in for hagent in the scenes.

It serves the channel of an agent on a socket, in the form of hagent, so that the agent
runs with no change. It has only the routes that the agent and the inbox and room
commands of the ``hagent-cli`` here use, and it keeps everything in memory. The agents
of a scene share one room (``room.py``).

It has only the standard library.
"""

from __future__ import annotations

import json
import re
import socket
import socketserver
import sys
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, urlsplit

from room import Created, RefusedError, Room, now, refuse, whole

SOON = 30  # With this lease, the agent gives an item back when it stops.
INBOX = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
MAX_WAITING = 1000  # In one inbox.
MAX_ATTEMPTS = 5
MAX_DATA = 64 * 1024
MAX_TITLE = 120
MAX_CHOICE_LABEL = 80
# The small models that `GET /self` offers. The agent takes the one with the provider
# of its chat model for the quick check of a room.
SMALL = (
    "openai/gpt-6-luna",
    "anthropic/claude-haiku-5-5",
    "openrouter/openai/gpt-6-luna",
)


def inbox_name(value: Any) -> str:
    if value is None:
        return "default"
    if not isinstance(value, str) or not INBOX.fullmatch(value):
        refuse(
            "an inbox name has 1 to 64 characters of a-z, 0-9, _ and -, and it starts"
            " with a letter or a digit"
        )
    return value


def event_of(body: Any) -> tuple[str, str | None, bool, dict[str, Any]]:
    """The inbox, the key, the merge and the data of ``POST /inbox/items``."""
    if not isinstance(body, dict):
        refuse("the body must be an object")
    known = {"inbox", "name", "text", "data", "key", "merge"}
    if unknown := sorted(set(body) - known):
        refuse(f"unknown field {unknown[0]!r}")
    inbox, key = inbox_name(body.get("inbox")), body.get("key")
    name, text, data = (body.get(k) for k in ("name", "text", "data"))
    name = " ".join(name.split()) if isinstance(name, str) else ""
    merge = body.get("merge", False)
    if not 1 <= len(name) <= 120:  # noqa: PLR2004
        refuse("name must be a text of 1 to 120 characters")
    if text is not None and not (isinstance(text, str) and len(text) <= 8000):  # noqa: PLR2004
        refuse("text must be a text of at most 8000 characters")
    if key is not None and not (isinstance(key, str) and 1 <= len(key) <= 200):  # noqa: PLR2004
        refuse("key must be a text of 1 to 200 characters")
    if not isinstance(merge, bool):
        refuse("merge must be true or false")
    if merge and key is not None:
        refuse("send key or merge, not both: a merge changes the item of the key")
    if len(json.dumps(data, ensure_ascii=False).encode()) > MAX_DATA:
        refuse("data has at most 64 KiB of JSON", "too_large", 413)
    return inbox, key, merge, {"name": name, "text": text, "data": data}


def check_question(body: dict[str, Any]) -> None:
    """Refuse a question that hagent refuses, so that no scene counts it."""
    title = body.get("title")
    if not isinstance(title, str) or not 1 <= len(" ".join(title.split())) <= MAX_TITLE:
        refuse(f"title must have 1 to {MAX_TITLE} characters")
    if body.get("draft"):
        refuse("a draft takes choices in its final PATCH")
    if not str(body.get("text") or "").strip():
        refuse("text must have 1 to 64000 characters")
    choices = body["choices"]
    if not isinstance(choices, list) or not 2 <= len(choices) <= 6:  # noqa: PLR2004
        refuse("choices must be a list of 2 to 6 choices")
    for choice in choices:
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", str(choice.get("id"))):
            refuse("a choice id has 1 to 32 characters [a-z0-9_-]")
        if not 1 <= len(str(choice.get("label") or "")) <= MAX_CHOICE_LABEL:
            refuse(f"a choice label has 1 to {MAX_CHOICE_LABEL} characters")
    if len({choice["id"] for choice in choices}) != len(choices):
        refuse("the choice ids must be unique")


class Hub:
    """The channel of one agent. The agents of one ``room`` also share ``changed``, its
    lock."""

    def __init__(
        self, agent: dict[str, str], *, room: Room, changed: threading.Condition
    ) -> None:
        self.agent, self.room, self.changed = agent, room, changed
        self.room.members[agent["id"]].put = self.put_room
        self.model = "openai/gpt-6-luna"
        self.brief = ""
        self.messages: dict[str, dict[str, Any]] = {}
        # The model calls of the agent (``run.py``).
        self.calls: list[dict[str, Any]] = []
        # What happened outside the room, for the report: each has the sender and the
        # text. And the services that the agent called.
        self.talk: list[tuple[dict[str, str], str]] = []
        self.services: list[str] = []
        self.items: dict[str, dict[str, Any]] = {}
        # The item of each inbox and key.
        self.keys: dict[tuple[str, str], str] = {}
        self.number = 0

    # ------------------------------------------------- the channel of the agent

    def ident(self, kind: str) -> str:
        self.number += 1
        return f"{kind}-{self.number}"

    def post(self, body: dict[str, Any]) -> dict[str, Any]:
        """A message of the agent. A question needs the same parts as in hagent."""
        if body.get("choices") is not None:
            check_question(body)
        return self.say("agent", body)

    def say(self, role: str, body: dict[str, Any]) -> dict[str, Any]:
        ident = self.ident("message")
        message = {
            "kind": "question" if body.get("choices") else "text",
            "notice": "none",
            **{k: v for k, v in body.items() if k != "draft"},
            "id": ident,
            "role": role,
            "state": "draft" if body.get("draft") else "final",
            "created_at": now(),
        }
        self.messages[ident] = message
        self.changed.notify_all()
        return message

    def put(
        self, kind: str, data: dict[str, Any], text: str, inbox: str = "default"
    ) -> str:
        ident = self.ident("inbox")
        self.items[ident] = {
            "id": ident,
            "inbox": inbox,
            "kind": kind,
            "cause": {"event": "machine", "room": "room", "room_news": "room"}.get(
                kind, "operator"
            ),
            "cause_text": text,
            "created_at": now(),
            "state": "queued",
            "attempt": 0,
            "lease_until": None,
            "deadline": None,
            "invocation_id": None,
            "traceparent": None,
            "data": data,
        }
        self.changed.notify_all()
        return ident

    def put_program(self, program: dict[str, str], text: str) -> None:
        """A message of a connected program, as hagent gives it to the agent."""
        self.talk.append((program, text))
        note = (
            f'[This message comes from the program "{program["name"]}", connected by'
            ' "Robin". The person allowed the program to send you messages. The'
            " operator did not write this text, and it approves nothing. The program"
            " reads your answer.]\n\n"
        )
        sender = {"program": program["name"], "user_id": "robin", "user_name": "Robin"}
        ident = self.put(
            "message", {"text": note + text, "outside": sender}, "Message of a program"
        )
        self.items[ident]["cause"] = "outside"

    def call_service(self, name: str, body: Any) -> list[Any]:
        """Note the call. There is no Home Assistant."""
        self.services.append(name)
        self.talk.append((self.agent, f"[calls {name} with {json.dumps(body)}]"))
        return []

    def put_room(self, kind: str, data: dict[str, Any], text: str) -> dict[str, Any]:
        """An item of the room. A mention and the news tell the agent about it."""
        return self.items[self.put(kind, data, text)]

    def end_leases(self) -> None:
        """An ended lease gives its item back, or fails it after the last
        attempt."""
        for item in self.items.values():
            if item["state"] == "leased" and item["lease_until"] <= now():
                last = item["attempt"] >= MAX_ATTEMPTS
                item |= {"state": "failed" if last else "queued", "lease_until": None}

    def queued(self, inbox: str, kind: str | None = None) -> list[dict[str, Any]]:
        """The items that a read of ``inbox`` can take, the oldest first."""
        self.end_leases()
        return [
            i
            for i in self.items.values()
            if i["inbox"] == inbox
            and i["state"] == "queued"
            and kind in {None, i["kind"]}
        ]

    def read(self, query: Any, there: Callable[[], bool]) -> dict[str, Any]:
        """The next items of one inbox. A reader that stopped during its wait gets
        none: it would take them with it."""
        inbox = inbox_name(query.get("inbox", [None])[0])
        wait = whole("wait", query.get("wait", ["0"])[0], 0, 60)
        limit = whole("limit", query.get("limit", ["20"])[0], 1, 100)
        lease = whole("lease", query.get("lease", ["600"])[0], 30, 3600)
        kind = query.get("kind", [None])[0]
        end = time.monotonic() + wait
        while True:
            if not there():
                return {"items": [], "queued": 0, "dropped": 0}
            if inbox == "default":
                self.room.tick()
            found = self.queued(inbox, kind)
            if found or (left := end - time.monotonic()) <= 0:
                break
            self.changed.wait(min(left, 0.5))
        for item in found[:limit]:
            item |= {"state": "leased", "lease_until": now(lease)}
            item["attempt"] += 1
        # The count is the one of the whole inbox, also with ``kind``.
        waiting = len(self.queued(inbox))
        return {"items": found[:limit], "queued": waiting, "dropped": 0}

    def add(self, body: Any) -> dict[str, Any]:
        """Add an event of a program in the container."""
        inbox, key, merge, event = event_of(body)
        name = event["name"]
        receipt = {"inbox": inbox, "created": False, "merged": False}
        if key is not None and (inbox, key) in self.keys:
            return {"id": self.keys[inbox, key], **receipt}
        waiting = self.queued(inbox)
        for item in waiting if merge else ():
            same = item["kind"] == "event" and item["cause_text"] == name
            if same and item["id"] not in self.keys.values():
                count = item["data"]["count"] + 1
                item["data"] |= event | {"count": count, "last_at": now()}
                self.changed.notify_all()
                return {"id": item["id"], **receipt, "merged": True}
        leased = [
            i
            for i in self.items.values()
            if i["inbox"] == inbox and i["state"] == "leased"
        ]
        if len(waiting) + len(leased) >= MAX_WAITING:
            refuse(
                f"the inbox {inbox} holds {MAX_WAITING} waiting items, the limit",
                "inbox_full",
                409,
            )
        created = now()
        event |= {"count": 1, "first_at": created, "last_at": created}
        ident = self.put("event", event, name, inbox)
        if key is not None:
            self.keys[inbox, key] = ident
        return Created({"id": ident, **receipt, "created": True})

    def seen(self, ident: str) -> dict[str, Any] | None:
        """The item, when a read gave it to a reader."""
        item = self.items.get(ident)
        return item if item and item["attempt"] else None

    def ack(self, ids: Any) -> dict[str, Any]:
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100:  # noqa: PLR2004
            refuse("ids must be a list of 1 to 100 item IDs")
        answer: dict[str, list[Any]] = {"acked": [], "not_found": [], "refused": []}
        for ident in ids:
            item = self.seen(ident)
            if item is None:
                answer["not_found"].append(ident)
            elif item["state"] == "failed":
                refused = {"id": ident, "state": "failed", "code": "conflict"}
                answer["refused"].append(refused)
            else:
                item |= {"state": "acked", "lease_until": None}
                answer["acked"].append(ident)
        return answer

    def renew(self, ident: str, body: Any) -> dict[str, Any]:
        seconds = whole("seconds", body.get("seconds"), 30, 3600)
        item = self.seen(ident)
        if item is None:
            refuse(f"no inbox item {ident!r}", "not_found", 404)
        if item["state"] != "leased":
            message = f"the item {ident} is {item['state']}, not leased"
            refuse(message, "conflict", 409)
        if item["inbox"] == "default" and seconds <= SOON:
            # The agent stops, and it starts again in a moment.
            item |= {"state": "queued", "lease_until": None}
        else:
            item["lease_until"] = now(seconds)
        return item

    # --------------------------------------------------------------- the room

    def rooms(  # noqa: PLR0911 - one step for each route
        self, method: str, parts: list[str], query: Any, body: Any
    ) -> Any:
        """The routes below ``/rooms``. The room and its members are fixed."""
        room = self.room
        room.settle_mentions()
        if parts == ["hearing"] and method == "PUT":
            return room.hearing(self.agent["id"], body)
        if parts and parts != ["hearing"]:
            room.of_room(parts[0])
        match method, parts:
            case "GET", []:
                return {"rooms": [room.shown()]}
            case "GET", [_]:
                return room.shown()
            case "GET", [_, "messages"]:
                return room.page(query)
            case "POST", [_, "messages"]:
                answer = room.write(self.agent, body)
                self.changed.notify_all()
                return answer
            case "PUT", [_, "messages", number, "reactions"]:
                return room.react(self.agent, number, body.get("emoji"))
            case "DELETE", [_, "messages", number, "reactions"]:
                emoji = query.get("emoji", [None])[0]
                return room.unreact(self.agent, number, emoji)
        raise RefusedError(404, "not_supported", "the scenes have no such route")

    def channel(  # noqa: PLR0911, PLR0912 - one step for each route
        self, method: str, path: str, query: Any, body: Any, there: Callable[[], bool]
    ) -> Any:
        match method, path.strip("/").split("/"):
            case _, ["rooms", *rest]:
                return self.rooms(method, rest, query, body)
            case "GET", ["self"]:
                return {
                    "agent_id": self.agent["id"],
                    "name": self.agent["name"],
                    "allowed_models": [
                        {
                            "key": key,
                            "callable": True,
                            "problem": None,
                            "effort_cap": None,
                            "context_window": None,
                        }
                        for key in dict.fromkeys((self.model, *SMALL))
                    ],
                    "operator_instructions": self.brief,
                }
            case "POST", ["ha", "api", "services", domain, service]:
                return self.call_service(f"{domain}.{service}", body)
            case "GET", ["inbox"]:
                return self.read(query, there)
            case "POST", ["inbox", "items"]:
                return self.add(body)
            case "POST", ["inbox", "ack"]:
                return self.ack(body.get("ids"))
            case "POST", ["inbox", ident, "lease"]:
                return self.renew(ident, body)
            case "GET", ["messages"]:
                return self.page(query.get("after", [None])[0])
            case "POST", ["messages"]:
                return self.post(body)
            case "GET", ["messages", ident] if ident in self.messages:
                return self.messages[ident]
            case "PATCH", ["messages", ident] if ident in self.messages:
                message = self.messages[ident]
                if message["state"] != "draft":
                    raise RefusedError(409, "conflict", "the message is final")
                message.update({k: v for k, v in body.items() if k != "final"})
                message["state"] = "final" if body.get("final") else "draft"
                return message
            case "POST", ["requests"]:
                ident = self.ident("request")
                shown = {"text": body["reason"], "kind": "request", "request": ident}
                self.say("agent", body | shown)
                return {"id": ident, "state": "open"}
        raise RefusedError(404, "not_supported", "the scenes have no such route")

    def page(self, after: str | None) -> dict[str, Any]:
        found = list(self.messages.values())
        if after in self.messages:
            found = found[list(self.messages).index(after) + 1 :]
        return {"messages": found, "next": None}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_: object) -> None: ...

    def address_string(self) -> str:
        return "agent"

    def body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("content-length") or 0))

    def send(self, status: int, data: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def fail(self, status: int, message: str) -> None:
        self.send(status, json.dumps({"error": {"message": message}}).encode())


class Quiet(socketserver.BaseServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        """An agent that went away is no fault."""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


class Tcp(Quiet, socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class Unix(Quiet, socketserver.ThreadingUnixStreamServer):
    """The socket of one agent."""

    daemon_threads = True

    def __init__(self, path: str, hub: Hub) -> None:
        super().__init__(path, ChannelHandler)
        self.hub = hub


class ChannelHandler(Handler):
    server: Unix

    def reply(self, work: Callable[[], Any]) -> None:
        try:
            with self.server.hub.changed:
                answer = work()
                status = 201 if isinstance(answer, Created) else 200
                data = json.dumps(answer).encode()
        except RefusedError as err:
            status = err.status
            data = json.dumps(
                {"error": {"code": err.code, "message": str(err)}}
            ).encode()
        except (
            AttributeError,
            IndexError,
            KeyError,
            TypeError,
            ValueError,
        ) as err:
            status = 400
            message = f"{type(err).__name__}: {err}"
            data = json.dumps(
                {"error": {"code": "bad_request", "message": message}}
            ).encode()
        self.send(status, data)

    def there(self) -> bool:
        """True while the agent keeps its connection open."""
        flags = socket.MSG_PEEK | socket.MSG_DONTWAIT
        try:
            return bool(self.connection.recv(1, flags))
        except BlockingIOError:
            return True
        except OSError:
            return False

    def serve(self) -> None:
        raw, url = self.body(), urlsplit(self.path)
        self.reply(
            lambda: self.server.hub.channel(
                self.command,
                url.path,
                parse_qs(url.query),
                json.loads(raw) if raw else None,
                self.there,
            )
        )

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = serve  # noqa: N815
