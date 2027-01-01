"""A fake channel: the routes that the default agent and the library use."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx2

from agent_cli.channel import Channel

TRACE = "ab" * 16
SPAN = "cd" * 8
# The agent, and another agent.
ME = "a1b2c3"
PEER = "b4d5e6"
TRACEPARENT = f"00-{TRACE}-{SPAN}-01"


@dataclass
class Call:
    method: str
    path: str
    body: Any
    traceparent: str | None
    params: dict[str, str] = field(default_factory=dict)


@dataclass
class FakeChannel:
    """``down`` makes the next calls fail with a transport error.
    ``refuse`` maps ``"METHOD /path"`` to a status and a code. ``lost_posts``
    final messages arrive, but their responses get lost. ``page`` is the size
    of a page of ``GET /messages`` and of a room. ``rooms`` has the messages of each
    room; an app with no rooms has none. ``members`` are the members of each room,
    and ``hears`` is what the agent program said. A lease of ``ends`` seconds ends
    when the worker drops the item. It comes back or fails after 5 attempts. ``files``
    has the attached files. ``older``: an app that does not know ``interim``.
    ``no_files``: an app that deleted the uploaded files.
    ``remarks``: ``lost`` takes an interim message and is gone before it answers, and
    ``refused`` takes none."""

    facts: dict[str, Any] = field(
        default_factory=lambda: {
            "agent_id": ME,
            "chat_model": {"key": "openai/gpt-4o-mini", "problem": None},
            "operator_instructions": "Be brief.",
            "early_replies": True,
        }
    )
    calls: list[Call] = field(default_factory=list)
    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    results: dict[str, Any] = field(default_factory=dict)
    refuse: dict[str, tuple[int, str]] = field(default_factory=dict)
    older: bool = False
    no_files: bool = False
    remarks: str = ""
    down: int = 0
    lost_acks: int = 0
    lost_posts: int = 0
    lost_room_posts: int = 0
    rooms: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    members: list[dict[str, Any]] = field(default_factory=list)
    hears: list[bool] = field(default_factory=list)
    page: int = 200
    ends: int = 0
    files: dict[str, bytes] = field(default_factory=dict)
    keys: dict[str, str] = field(default_factory=dict)
    # The options of the message box.
    options: list[dict[str, Any]] = field(default_factory=list)
    version: int = 0

    def __post_init__(self) -> None:
        self._lock = threading.Lock()
        self._expiring: set[str] = set()

    def dropped(self, ident: str) -> None:
        """A retry lease must outlast the request that sets it."""
        with self._lock:
            if ident in self._expiring:
                self._expiring.remove(ident)
                item = self.items[ident]
                item["state"] = "queued" if item["attempt"] < 5 else "failed"

    def put(self, kind: str, data: Mapping[str, Any], **fields: Any) -> str:
        with self._lock:
            ident = f"inbox-{len(self.items) + 1}"
            self.items[ident] = {
                "id": ident,
                "inbox": "default",
                "kind": kind,
                "cause": "operator",
                "cause_text": "Operator message",
                "created_at": "2026-12-10T10:00:00+00:00",
                "state": "queued",
                "attempt": 0,
                "deadline": None,
                "traceparent": TRACEPARENT,
                "data": dict(data),
                **fields,
            }
            return ident

    def event(self, inbox: str, text: str) -> str:
        """An item that a program added."""
        data = {"name": "job", "text": text, "data": None}
        return self.put("event", data, cause="agent", inbox=inbox)

    def stop(self, ident: str) -> None:
        """The operator stops the turn of an item."""
        with self._lock:
            self.items[ident]["state"] = "expired"
            self.items[ident]["data"]["ended_by"] = "operator"
            for message in self.messages.values():
                if message["state"] == "draft" and message.get("in_reply_to") == ident:
                    message["state"] = "cut"

    def mention(
        self, sender: Mapping[str, Any], text: str, room: str = "room-1"
    ) -> str:
        """A message in ``room`` that mentions the agent, and its inbox item."""
        message = self.write(room, sender, text)
        data = {
            "room": {"id": room, "name": "Heating plan"},
            "message_id": message["id"],
            "sender": dict(sender),
            "text": text,
        }
        return self.put("room", data, cause="room", cause_text="A mention")

    def news(self, first: int, last: int, room: str = "room-1") -> str:
        """The inbox item for the messages ``first`` to ``last``."""
        data = {
            "room": {"id": room, "name": "Heating plan"},
            "from": first,
            "to": last,
            "count": last - first + 1,
        }
        return self.put("room_news", data, cause="room", cause_text="New messages")

    def react(self, room: str, number: int, emoji: str) -> None:
        """A reaction of the agent."""
        me = {"kind": "agent", "id": self.facts["agent_id"], "name": "Me"}
        found = self.rooms[room][number - 1].setdefault("reactions", [])
        found.append({"emoji": emoji, "by": [me]})

    def write(self, room: str, sender: Mapping[str, Any], text: str) -> dict[str, Any]:
        written = self.rooms.setdefault(room, [])
        message = {
            "id": len(written) + 1,
            "at": "2026-12-25T10:00:00+00:00",
            "sender": dict(sender),
            "text": text,
            "withheld": False,
            "mentions": [],
        }
        written.append(message)
        return message

    def state(self, ident: str) -> str:
        return str(self.items[ident]["state"])

    def posted(self, kind: str = "text") -> list[dict[str, Any]]:
        found = self.messages.values()
        return [m for m in found if m.get("kind", "text") == kind]

    def channel(self) -> Channel:
        return Channel(transport=httpx2.MockTransport(self.handle))

    # ------------------------------------------------------------ routes

    def handle(  # noqa: PLR0911 - one return for each fault
        self, request: httpx2.Request
    ) -> httpx2.Response:
        path = request.url.path
        raw = request.content
        body: Any = raw if path == "/files" else json.loads(raw or b"null")
        with self._lock:
            if self.down:
                self.down -= 1
                msg = "no socket yet"
                raise httpx2.ConnectError(msg, request=request)
            self.calls.append(
                Call(
                    request.method,
                    path,
                    body,
                    request.headers.get("traceparent"),
                    dict(request.url.params),
                )
            )
            refused = self.refuse.get(f"{request.method} {path}")
            if refused is not None:
                return _error(*refused)
            if path == "/inbox":
                found = self._read(
                    int(request.url.params["limit"]),
                    request.url.params.get("kind"),
                    request.url.params.get("inbox", "default"),
                )
            elif (request.method, path) == ("GET", "/messages"):
                return self._chat(request.url.params.get("after"))
            elif path == "/rooms/hearing" and self.members:
                self.hears.append(body["hears"])
                return _json(body)
            elif path.startswith("/rooms/"):
                return self._room(request, path.split("/")[2], body)
            else:
                remark = isinstance(body, dict) and body.get("interim")
                if remark and self.remarks == "refused":
                    return _error(429, "rate_limited")
                answer = self._route(request.method, path, body)
                if remark and self.remarks == "lost":
                    self.remarks, self.down = "", 1000
                    msg = "the response got lost"
                    raise httpx2.ReadError(msg, request=request)
                posted = (request.method, path) == ("POST", "/messages")
                if self.lost_posts and posted and "kind" not in body:
                    self.lost_posts -= 1
                    msg = "the response got lost"
                    raise httpx2.ReadError(msg, request=request)
                return answer
        if not found:
            # The real channel waits. A short wait keeps the test loop calm.
            time.sleep(0.01)
        return _json({"items": found, "queued": 0, "dropped": 0})

    def _chat(self, after: str | None) -> httpx2.Response:
        """The messages of the agent after a message or an inbox item."""
        found = list(self.messages.values())
        if after in self.messages:
            found = found[list(self.messages).index(after) + 1 :]
        elif after is not None and after not in self.items:
            return _error(404, "not_found")
        page = found[: self.page]
        more = len(found) > len(page)
        return _json({"messages": page, "next": page[-1]["id"] if more else None})

    def _room(self, request: httpx2.Request, room: str, body: Any) -> httpx2.Response:
        if room not in self.rooms:
            return _error(404, "not_found")
        if request.method == "GET" and not request.url.path.endswith("/messages"):
            return _json({"id": room, "members": self.members})
        if request.method == "POST":
            if len(body["text"]) > 8000:
                return _error(400, "bad_request")
            me = {"kind": "agent", "id": self.facts["agent_id"], "name": "Me"}
            message = self.write(room, me, body["text"])
            if self.lost_room_posts:
                self.lost_room_posts -= 1
                msg = "the response got lost"
                raise httpx2.ReadError(msg, request=request)
            return _json(message, 201)
        params = request.url.params
        found, limit = self.rooms[room], min(self.page, int(params["limit"]))
        if "after" in params:
            found = [m for m in found if m["id"] > int(params["after"])][:limit]
        else:
            found = found[-limit:]
        first, last = (found[0]["id"], found[-1]["id"]) if found else (1, 0)
        more = bool(found) and last < len(self.rooms[room])
        before = first if first > 1 else None
        page = {"messages": found, "before": before, "after": last if more else None}
        return _json(page)

    def _read(self, limit: int, kind: str | None, inbox: str) -> list[dict[str, Any]]:
        found = [
            i
            for i in self.items.values()
            if i["state"] == "queued"
            and i["inbox"] == inbox
            and (kind is None or i["kind"] == kind)
        ]
        # The app gives an item about a planned stop first.
        found = sorted(found, key=lambda i: i["kind"] != "shutdown")[:limit]
        for item in found:
            item["state"] = "leased"
            item["attempt"] += 1
        return [dict(i) for i in found]

    def _route(  # noqa: PLR0911, PLR0912 - one return for each route
        self, method: str, path: str, body: Any
    ) -> httpx2.Response:
        parts = path.strip("/").split("/")
        match method, parts:
            case "GET", ["self"]:
                return _json(self.facts)
            case "GET", ["messages", "options"]:
                return _json({"options": self.options, "version": self.version})
            case "PUT", ["messages", "options"]:
                given = self.calls[-1].params.get("if_version")
                if given is not None and int(given) != self.version:
                    return _error(409, "conflict")
                self.options, self.version = body["options"], self.version + 1
                return _json({"options": self.options, "version": self.version})
            case "POST", ["messages"] if (
                self.older and body.get("draft") and body.get("key")
            ):
                return _error(400, "bad_request")
            case "POST", ["messages"]:
                for name in filter(None, map(body.get, ("in_reply_to", "started_by"))):
                    if name not in {*self.items, *self.messages, "agent"}:
                        return _error(404, "not_found")
                    if name in self.items and _stopped(self.items[name]):
                        return _error(409, "stopped")
                if self.no_files and body.get("attachments"):
                    return _error(400, "bad_request")
                for known in self.messages.values():
                    if body.get("key") and known.get("key") == body["key"]:
                        return _json(known)
                ident = f"post-{len(self.messages):032x}"
                state = "draft" if body.get("draft") else "final"
                base: dict[str, Any] = {
                    "role": "agent",
                    "kind": "text",
                    "notice": "none",
                }
                if self.older:
                    body.pop("interim", None)
                else:
                    base["interim"] = False
                    if state == "draft":
                        base["live"] = 1
                self.messages[ident] = {**base, **body, "id": ident}
                self.messages[ident]["state"] = state
                return _json(self.messages[ident], 201)
            case "PATCH", ["messages", ident]:
                return self._patch(self.messages[ident], body)
            case "GET", ["messages", ident] if ident not in self.messages:
                return _error(404, "not_found")
            case "GET", ["messages", ident]:
                return _json(self.messages[ident])
            case "POST", ["inbox", "items"]:
                return self._add(body)
            case "GET", ["inbox", ident] if ident in self.items:
                return _json(self.items[ident])
            case "POST", ["inbox", "ack"]:
                return self._ack(body["ids"])
            case "POST", ["inbox", ident, "lease"]:
                item = self.items[ident]
                if body["seconds"] == self.ends:
                    self._expiring.add(ident)
                return _json(item)
            case "POST", ["inbox", ident, "result"] if (
                self.items[ident]["state"] == "expired"
            ):
                return _error(409, "expired")
            case "POST", ["inbox", ident, "result"]:
                self.results[ident] = body["result"]
                self.items[ident]["state"] = "acked"
                return _json(self.items[ident])
            case "GET", ["inbox", _, "files", ident] if ident in self.files:
                return httpx2.Response(200, content=self.files[ident])
            case "POST", ["files"]:
                ident = f"file-{len(self.files):032x}"
                self.files[ident] = body
                return _json({"id": ident, "content_type": "image/png"}, 201)
            case "POST", ["requests"]:
                return _json({"id": "req-1", "state": "open", **body}, 201)
        return _error(404, "not_supported")

    def _add(self, body: dict[str, Any]) -> httpx2.Response:
        assert len(body["text"]) <= 8000
        assert len(body["name"]) <= 120
        ident = self.keys.get(body["key"])
        if ident is None:
            ident = self.keys[body["key"]] = f"inbox-{len(self.items) + 1}"
            self.items[ident] = {
                "id": ident,
                "inbox": body["inbox"],
                "kind": "event",
                "cause": "agent",
                "created_at": "2026-12-10T10:00:00+00:00",
                "state": "queued",
                "attempt": 0,
                "traceparent": TRACEPARENT,
                "data": {k: body[k] for k in ("name", "text", "data")},
            }
        return _json({"id": ident}, 201)

    def _patch(  # noqa: PLR0911 - one return for each fault
        self, message: dict[str, Any], body: Any
    ) -> httpx2.Response:
        if list(body) == ["in_reply_to"] and body["in_reply_to"] is not None:
            others = [m.get("in_reply_to") for m in self.messages.values()]
            if message["state"] != "final" or body["in_reply_to"] in others:
                return _error(409, "conflict")
            message.update(body)
            return _json(message)
        if message["state"] != "draft":
            return _error(409, "conflict")
        if self.no_files and body.get("attachments"):
            return _error(400, "bad_request")
        if "append" in body:
            message["text"] += body["append"]
        if live := body.get("live"):
            if self.older:
                return _error(400, "invalid_request")
            if live["rev"] != message["live"]:
                return _error(409, "conflict")
            message["text"] = message["text"][: live["from"]] + live["text"]
            message["live"] += 1
            return _json({"id": message["id"], "live": message["live"]})
        message.update({k: v for k, v in body.items() if k not in {"append", "final"}})
        if body.get("interim"):
            message["in_reply_to"] = None
        if body.get("final"):
            message["state"] = "final"
        return _json(message)

    def _ack(self, ids: list[str]) -> httpx2.Response:
        answer: dict[str, list[Any]] = {"acked": [], "not_found": [], "refused": []}
        for ident in ids:
            item = self.items.get(ident)
            if item is None:
                answer["not_found"].append(ident)
            elif _stopped(item):
                item["data"]["stop_confirmed_at"] = "2026-12-10T10:00:00+00:00"
                answer["acked"].append(ident)
            elif item["state"] in {"expired", "failed"}:
                refused = {"id": ident, "state": item["state"], "code": "conflict"}
                answer["refused"].append(refused)
            elif self.lost_acks:
                # The ack arrives nowhere, and the lease ends.
                self.lost_acks -= 1
                item["state"] = "queued"
                answer["acked"].append(ident)
            else:
                item["state"] = "acked"
                answer["acked"].append(ident)
        return _json(answer)


def _stopped(item: Mapping[str, Any]) -> bool:
    return bool(
        item["state"] == "expired" and item["data"].get("ended_by") == "operator"
    )


def _json(data: Any, status: int = 200) -> httpx2.Response:
    return httpx2.Response(status, json=data)


def _error(status: int, code: str) -> httpx2.Response:
    error = {"code": code, "message": f"refused: {code}", "retry_after": None}
    return httpx2.Response(status, json={"error": error})
