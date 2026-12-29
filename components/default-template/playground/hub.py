"""The stand-in for hagent in the playground.

It serves three things, with only the standard library:

- the channel of the agent at /hagent/ipc/hagent.sock, in the form of hagent, so
  that the agent runs with no change. It has only the routes that the agent
  and the inbox and room commands of the hagent-cli here use, and it keeps
  everything in memory. It has one room (room.py). The developer writes there as a
  person or as the second agent;
- the model addresses at 127.0.0.1:3180. It adds the key, sends the call to the
  provider and records it;
- the page and its API at port 8000. The chat on the page comes only from the
  recorded model calls (conversation.py).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import os
import re
import socket
import socketserver
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from conversation import Answer, Conversation, Fork, read_answer
from room import Created, Member, RefusedError, Room, now, refuse, whole

IPC = Path("/hagent/ipc")
PAGE = Path(__file__).with_name("index.html")
PORT = os.environ.get("PLAY_PORT", "8321")
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
# One more address (host:port), to open the page from another computer.
HOSTS |= {os.environ["PLAY_HOST"]} if os.environ.get("PLAY_HOST") else set()
BRIEF = (
    "A developer tries you out on a workstation. There is no Home Assistant and no"
    " hagent here. Of hagent-cli, only `inbox read`, `inbox add`, `inbox ack`,"
    " `inbox renew`, `room list`, `room get`, `room read`, `room post`, `room react`"
    " and `room unreact` work. There is one room, with a second agent in it. You"
    " cannot send a message, a question or a request with hagent-cli. In a turn of the"
    " chat that nobody waits for, first write what you would send with `message post`"
    " as your text: the developer sees it on the page. Then call `end_silently`. Do"
    " not do this in a turn of a room. Your shell and tmux work. The container has no"
    " systemd: run a service in its own tmux session. It stops when the developer"
    " selects Stop or New chat, and when your program starts again."
)
# The path of the agent, the host, the path of the provider and its key.
OPENAI = ("api.openai.com", "/v1", "OPENAI_API_KEY")
OPENROUTER = ("openrouter.ai", "/api/v1", "OPENROUTER_API_KEY")
ANTHROPIC = ("api.anthropic.com", "/v1", "ANTHROPIC_API_KEY")
# The files that the page shows. A type of another kind stays text.
FILE = re.compile(r"data:(image/(?:png|jpeg|gif|webp)|application/pdf);base64,")
MODEL_PATHS = ("/responses", "/chat/completions", "/messages")
AWAY = 90  # The agent reads its inbox more often than this, in seconds.
SOON = 30  # With this lease, the agent gives an item back when it stops.
INBOX = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
MAX_WAITING = 1000  # In one inbox.
MAX_ATTEMPTS = 5
MAX_DATA = 64 * 1024
# The small models that `GET /self` offers. The agent takes the one with the provider
# of its chat model for the quick check of a room.
SMALL = (
    "openai/gpt-6-luna",
    "anthropic/claude-haiku-5-5",
    "openrouter/openai/gpt-6-luna",
)
# The members of the room, and the person who uses the page.
AGENT = {"kind": "agent", "id": "playground", "name": "Playground"}
SECOND = {"kind": "agent", "id": "second", "name": "Second agent"}
PERSON = {"kind": "person", "id": "developer", "name": "Developer"}
WRITER = {"user_id": PERSON["id"], "user_name": PERSON["name"]}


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


class Hub:
    """The channel of one agent. More than one agent can share a ``room``: then they
    also share ``changed``, its lock."""

    def __init__(
        self,
        agent: dict[str, str] = AGENT,
        *,
        room: Room | None = None,
        changed: threading.Condition | None = None,
        controlled: bool = True,
    ) -> None:
        self.changed = changed or threading.Condition(threading.RLock())
        self.agent = agent
        # False: no run.py starts the agent, so no "Stop" can hold it.
        self.controlled = controlled
        # The developer hears each message as the second agent.
        self.room = room or Room([Member(agent), Member(SECOND, can_hear=True)], PERSON)
        self.room.members[agent["id"]].put = self.put_room
        self.model = os.environ.get("PLAY_MODEL", "openai/gpt-6-luna")
        self.effort = "low"
        self.brief = BRIEF
        self.runs: list[dict[str, Any]] = []
        self.files: dict[str, tuple[str, bytes]] = {}  # The type and the data.
        self.items: dict[str, dict[str, Any]] = {}
        # The item of each inbox and key.
        self.keys: dict[tuple[str, str], str] = {}
        self.number = 0
        self.orders = 0
        self.last_read = 0.0
        if controlled:
            IPC.joinpath("control.json").unlink(missing_ok=True)
        self.new_run()

    # --------------------------------------------------------------- the chat

    @property
    def run(self) -> dict[str, Any]:
        return self.runs[-1]

    @property
    def messages(self) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = self.run["messages"]
        return found

    def new_run(self) -> None:
        self.room.clear()
        self.runs.append(
            {
                "started": now(),
                "messages": {},
                "room": self.room.messages,
                "calls": [],
                "conversation": Conversation(),
            }
        )
        self.items = {}
        self.keys = {}

    def ident(self, kind: str) -> str:
        self.number += 1
        return f"{kind}-{self.number}"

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

    def put_room(self, kind: str, data: dict[str, Any], text: str) -> dict[str, Any]:
        """An item of the room. A mention and the news tell the agent about it."""
        return self.items[self.put(kind, data, text)]

    # ------------------------------------------------- the channel of the agent

    def held(self) -> bool:
        """True until the agent started again after "Stop" or "New chat"."""
        if not self.controlled:
            return False
        try:
            return IPC.joinpath("control.done").read_text() != str(self.orders)
        except OSError:
            return True

    def end_leases(self) -> None:
        """An ended lease gives its item back, or fails it after the last
        attempt."""
        for item in self.items.values():
            if item["state"] == "leased" and item["lease_until"] <= now():
                last = item["attempt"] >= MAX_ATTEMPTS
                item |= {"state": "failed" if last else "queued", "lease_until": None}

    def queued(self, inbox: str) -> list[dict[str, Any]]:
        """The items that a read of ``inbox`` can take, the oldest first."""
        self.end_leases()
        items = self.items.values()
        return [i for i in items if i["inbox"] == inbox and i["state"] == "queued"]

    def read(self, query: Any, there: Callable[[], bool]) -> dict[str, Any]:
        """The next items of one inbox. A reader that stopped during its wait gets
        none: it would take them with it."""
        inbox = inbox_name(query.get("inbox", [None])[0])
        wait = whole("wait", query.get("wait", ["0"])[0], 0, 60)
        limit = whole("limit", query.get("limit", ["20"])[0], 1, 100)
        lease = whole("lease", query.get("lease", ["600"])[0], 30, 3600)
        end = time.monotonic() + wait
        while True:
            if not there():
                return {"items": [], "queued": 0, "dropped": 0}
            if inbox == "default":
                self.last_read = time.monotonic()
                self.room.tick()
            found = [] if self.held() else self.queued(inbox)
            if found or (left := end - time.monotonic()) <= 0:
                break
            self.changed.wait(min(left, 0.5))
        for item in found[:limit]:
            item |= {"state": "leased", "lease_until": now(lease)}
            item["attempt"] += 1
        return {"items": found[:limit], "queued": len(found[limit:]), "dropped": 0}

    def add(self, body: Any) -> dict[str, Any]:
        """Add an event of a program in the container."""
        if self.held():
            # A program of the time before "Stop" or "New chat": it ends now.
            refuse("the agent starts again", "unavailable", 503)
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
        if method != "GET" and self.held():
            # A program of the time before "Stop" or "New chat".
            refuse("the agent starts again", "unavailable", 503)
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
        raise RefusedError(404, "not_supported", "the playground has no such route")

    def channel(  # noqa: PLR0911 - one step for each route
        self, method: str, path: str, query: Any, body: Any, there: Callable[[], bool]
    ) -> Any:
        match method, path.strip("/").split("/"):
            case _, ["rooms", *rest]:
                return self.rooms(method, rest, query, body)
            case "GET", ["self"]:
                return {
                    "agent_id": self.agent["id"],
                    "name": self.agent["name"],
                    "chat_model": {
                        "key": self.model,
                        "problem": None,
                        "reasoning_effort": self.effort or None,
                    },
                    "models": list(dict.fromkeys((self.model, *SMALL))),
                    "operator_instructions": self.brief,
                }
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
                return self.say("agent", body)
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
        raise RefusedError(404, "not_supported", "the playground has no such route")

    def page(self, after: str | None) -> dict[str, Any]:
        found = list(self.messages.values())
        if after in self.messages:
            found = found[list(self.messages).index(after) + 1 :]
        return {"messages": found, "next": None}

    # ------------------------------------------------------- the API of the page

    def state(self, number: int | None, fork: int | None, seen: str) -> dict[str, Any]:
        """The state of the page. ``chat`` is absent when the page already has
        the version ``seen``."""
        run = self.runs[number] if number is not None else self.run
        self.room.settle_mentions()
        forks = run["conversation"].forks
        shown = forks[fork] if fork is not None else run["conversation"].current
        size = sum(len(c["raw"]) for c in run["calls"])
        ended = sum(c["seconds"] is not None for c in run["calls"])
        version = json.dumps(
            [run["started"], shown and shown.number, len(forks), ended, size]
        )
        state = {
            "model": self.model,
            "effort": self.effort,
            "brief": self.brief,
            "runs": [
                {
                    "models": sorted({c["model"] for c in r["calls"]}),
                    "text": next(
                        (m["text"] for m in (*r["messages"].values(), *r["room"])),
                        "(empty)",
                    )[:60],
                }
                for r in self.runs
            ],
            "sent": [m for m in run["messages"].values() if m["role"] == "operator"],
            "tokens": sum(tokens(c["usage"]) for c in run["calls"]),
            "busy": any(
                i["state"] in {"queued", "leased"} and i["inbox"] == "default"
                for i in self.items.values()
            ),
            "connected": time.monotonic() - self.last_read < AWAY and not self.held(),
            "beside": self.beside(run) if run is self.run else [],
            "inboxes": self.waiting() if run is self.run else [],
            "room": run["room"],
            "quiet": self.room.quiet,
            "hears": self.room.members[self.agent["id"]].can_hear,
            "collects": self.room.waits(self.room.members[self.agent["id"]]),
            "version": version,
        }
        if version != seen:
            state["chat"] = shown and self.light(self.chat(run, shown))
        return state

    def light(self, value: Any) -> Any:
        """``value`` with the address of each file in place of its data. The page
        gets its state two times each second. The recorded call has the data."""
        if isinstance(value, list):
            return [self.light(v) for v in value]
        if isinstance(value, dict):
            if value.get("type") == "base64" and isinstance(value.get("data"), str):
                data = f"data:{value.get('media_type')};base64,{value['data']}"
                return value | {"data": self.light(data)}
            return {k: self.light(v) for k, v in value.items()}
        if isinstance(value, str) and (found := FILE.match(value)):
            name = hashlib.sha256(value.encode()).hexdigest()[:16]
            if name not in self.files:
                self.files[name] = (found[1], base64.b64decode(value[found.end() :]))
            return f"/api/files/{name}"
        return value

    def chat(self, run: dict[str, Any], fork: Fork) -> dict[str, Any]:
        """One fork as the page shows it, with the facts of each call."""
        rows = []
        for row in fork.rows:
            if row["type"] == "call":
                call = run["calls"][row["number"]]
                facts = ("model", "created_at", "status", "usage", "seconds")
                row = row | {k: call[k] for k in facts}  # noqa: PLW2901
                if call["seconds"] is None:  # The answer still arrives.
                    text = bytes(call["raw"]).decode(errors="replace")
                    row["output"] = read_answer(text).items
            rows.append(row)
        return {
            "number": fork.number,
            "parent": fork.parent,
            "why": fork.why,
            "head": fork.head,
            "rows": rows,
            "children": [
                {"number": f.number, "why": f.why}
                for f in run["conversation"].forks
                if f.parent == fork.number
            ],
        }

    def recorded(self, run: int, number: int) -> dict[str, Any]:
        """The request and the response of one call, as they were."""
        call = self.runs[run]["calls"][number]
        return {"request": call["request"], "response": call["response"]}

    def waiting(self) -> list[dict[str, Any]]:
        """The items that wait in the inboxes that the agent does not read."""
        self.end_leases()
        return [
            {
                "inbox": i["inbox"],
                "id": i["id"],
                "name": i["cause_text"],
                "text": i["data"].get("text"),
                "state": i["state"],
                "attempt": i["attempt"],
            }
            for i in self.items.values()
            if i["inbox"] != "default" and i["state"] in {"queued", "leased"}
        ]

    def beside(self, run: dict[str, Any]) -> list[dict[str, Any]]:
        """What is not a part of a model call now: a message or an event that no
        call has yet, a question that waits, and a text that did not come from a
        model."""
        found = []
        read = "\n".join(
            text
            for call in run["calls"]
            for value in (call["request"], call["output"])
            for text in texts_of(value)
        )
        messages = list(self.messages.values())
        operator = [m["created_at"] for m in messages if m["role"] == "operator"]
        asked = max(operator, default="")
        for message in messages:
            text = message["text"].strip()
            waits = self.items.get(message.get("item", ""), {}).get("state")
            asks = message["kind"] == "request" or message.get("choices")
            if message["role"] == "operator":
                if waits in {"queued", "leased"} and text not in read:
                    found.append(message | {"beside": "waits"})
            elif asks and not message.get("answered"):
                found.append(message | {"beside": "asks"})
            elif (
                message["kind"] != "step"
                and message["state"] == "final"
                and message["created_at"] > asked
                # One message can hold the texts of more than one call.
                and any(part.strip() not in read for part in text.split("\n\n"))
            ):
                found.append(message | {"beside": "program"})
        for item in self.items.values():
            waits = item["inbox"] == "default" and item["state"] in {"queued", "leased"}
            # The first line of each prompt names the item.
            if item["kind"] == "event" and waits and f"{item['id']};" not in read:
                text = "\n".join(
                    filter(None, (item["cause_text"], item["data"]["text"]))
                )
                found.append({"id": item["id"], "text": text, "beside": "waits"})
        return found

    def end_turns(self) -> None:
        """End the work of the model. The readers of the other inboxes end too, so
        their items wait for the next reader."""
        for item in self.items.values():
            if item["inbox"] == "default":
                item |= {"state": "acked", "lease_until": None}
            elif item["state"] == "leased":
                item |= {"state": "queued", "lease_until": None}

    def order(self, *, reset: bool) -> None:
        self.orders += 1
        # The agent says it again when it starts.
        self.room.members[self.agent["id"]].can_hear = False
        new = IPC / "control.new"
        new.write_text(json.dumps({"number": self.orders, "reset": reset}))
        new.replace(IPC / "control.json")

    def act(self, action: str, body: Any) -> Any:
        match action:
            case "settings":
                self.model = str(body["model"]).strip()
                self.effort = str(body["effort"])
                self.brief = str(body["brief"])
            case "send":
                if body.get("fresh"):
                    self.act("reset", {})
                text = str(body["text"])
                event = bool(body.get("event"))
                message = self.say("operator", {"text": text, "event": event})
                if event:
                    data = {"trigger": {"trigger_id": "playground"}, "text": text}
                    cause = "A trigger of the playground"
                    message["item"] = self.put("trigger", data, cause)
                else:
                    data = {"text": text, **WRITER}
                    message["item"] = self.put("message", data, "Operator message")
            case "room":
                sender = SECOND if body.get("as") == "agent" else PERSON
                mention = [self.agent["id"]] if body.get("mention") else []
                self.room.write(sender, {"text": body["text"], "mention": mention})
            case "react":
                # A second click takes the reaction back.
                number, emoji = str(body["id"]), body["emoji"]
                found = self.room.messages[int(number) - 1]["reactions"]
                mine = any(r["emoji"] == emoji and PERSON in r["by"] for r in found)
                act = self.room.unreact if mine else self.room.react
                act(PERSON, number, emoji)
            case "answer":
                message = self.messages[body["id"]]
                choice = message["choices"][int(body["choice"])]
                message["answered"] = choice.get("label")
                data = {"message_id": body["id"], "choice": choice, **WRITER}
                self.put("answer", data, "Answer of the operator")
            case "decide":
                message = self.messages[body["id"]]
                message["answered"] = "Approved" if body["approve"] else "Refused"
                version = 1 if body["approve"] else None
                decision = {"request_id": message["request"], "version": version}
                decision |= WRITER
                self.put("request_decision", decision, "Decision of the operator")
            case "stop":
                self.end_turns()
                self.order(reset=False)
            case "reset":
                self.new_run()
                self.order(reset=True)
            case _:
                raise RefusedError(404, "not_found", "no such action")
        self.changed.notify_all()
        return {}


hub = Hub()


def tokens(usage: dict[str, Any]) -> int:
    first = usage.get("input_tokens", usage.get("prompt_tokens")) or 0
    last = usage.get("output_tokens", usage.get("completion_tokens")) or 0
    return int(first + last)


def texts_of(value: Any) -> Iterator[str]:
    """Each text in ``value``, also in the arguments of a tool call."""
    if isinstance(value, str):
        yield value
        if value.startswith("{"):
            with contextlib.suppress(ValueError):
                yield from texts_of(json.loads(value))
    elif isinstance(value, dict):
        for each in value.values():
            yield from texts_of(each)
    elif isinstance(value, list):
        for each in value:
            yield from texts_of(each)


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

    def hub(self) -> Hub:
        return hub

    def reply(self, work: Callable[[], Any]) -> None:
        try:
            with self.hub().changed:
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


class ChannelHandler(Handler):
    def hub(self) -> Hub:
        """The hub of the agent of this socket."""
        found: Hub = getattr(self.server, "hub", hub)
        return found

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
            lambda: self.hub().channel(
                self.command,
                url.path,
                parse_qs(url.query),
                json.loads(raw) if raw else None,
                self.there,
            )
        )

    do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = serve  # noqa: N815


class ModelHandler(Handler):
    """Sends a model call to its provider and records it. The scenes change the
    methods before ``do_POST``."""

    def target(self) -> tuple[Hub, str]:
        """The hub of the agent that calls, and the path of the call."""
        return hub, self.path

    def key(self, variable: str) -> str | None:
        return os.environ.get(variable)

    def stops(self) -> str | None:
        """Why no more call can go out now."""
        return None

    def record(self, call: dict[str, Any]) -> None:
        """Get a new call. Its usage is there when ``do_POST`` ends."""

    def connect(self, host: str) -> http.client.HTTPConnection:
        return http.client.HTTPSConnection(host, timeout=600)

    def do_POST(self) -> None:  # noqa: PLR0915 - one call from start to end
        raw = self.body()
        hub, path = self.target()
        name, _, rest = path.removeprefix("/llm/").partition("/v1")
        if name not in {"openai", "anthropic"} or rest not in MODEL_PATHS:
            self.fail(404, "the playground has no such model address")
            return
        body = json.loads(raw)
        host, base, variable = ANTHROPIC if name == "anthropic" else OPENAI
        model = str(body.get("model"))
        if model.startswith("openrouter/"):
            host, base, variable = OPENROUTER
            raw = json.dumps(
                body | {"model": model.removeprefix("openrouter/")}
            ).encode()
        key = self.key(variable)
        call: dict[str, Any] = {
            "model": model,
            "created_at": now(),
            "status": None,
            "request": body,
            "response": None,
            "output": [],
            "usage": {},
            "seconds": None,
            "raw": bytearray(),
        }
        with hub.changed:
            run = hub.run
            call["number"] = len(run["calls"])
            run["calls"].append(call)
            run["conversation"].start(call["number"], body)
        self.record(call)
        started = time.monotonic()
        if why := self.stops():
            # The agent takes it as a spent budget: it waits and tries no more.
            call |= {"status": 402, "seconds": 0}
            run["conversation"].end(call["number"], Answer(error=why))
            self.fail(402, why)
            return
        if not key:
            message = f"{variable} is not set where you started the playground"
            call |= {"status": 401, "seconds": 0}
            run["conversation"].end(call["number"], Answer(error=message))
            self.fail(401, message)
            return
        headers = {"content-type": "application/json", "accept-encoding": "identity"}
        for each in ("accept", "anthropic-version", "anthropic-beta"):
            if value := self.headers.get(each):
                headers[each] = value
        if name == "anthropic":
            headers["x-api-key"] = key
        else:
            headers["authorization"] = f"Bearer {key}"
        connection = self.connect(host)
        try:
            connection.request("POST", f"{base}{rest}", raw, headers)
            answer = connection.getresponse()
            call["status"] = answer.status
            self.send_response(answer.status)
            kind = answer.headers.get("content-type", "application/json")
            self.send_header("content-type", kind)
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            while part := answer.read1(65536):
                call["raw"] += part
                self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except OSError as err:
            self.close_connection = True
            if call["status"] is None:
                call["status"] = 502
                call["raw"] += str(err).encode()
                self.fail(502, f"no connection to {host}: {err}")
        finally:
            connection.close()
            found = read_answer(call["raw"].decode(errors="replace"))
            with hub.changed:
                call |= {
                    "response": found.response,
                    "output": found.items,
                    "usage": found.usage,
                    "seconds": round(time.monotonic() - started, 1),
                }
                run["conversation"].end(call["number"], found)

    def fail(self, status: int, message: str) -> None:
        self.send(status, json.dumps({"error": {"message": message}}).encode())


class PageHandler(Handler):
    """The page. A web site in the same browser must not reach it: the host
    must be this computer, and a write must be JSON."""

    def local(self) -> bool:
        if self.headers.get("host") in HOSTS:
            return True
        self.send(403, b"Open the playground at 127.0.0.1.", "text/plain")
        return False

    def do_GET(self) -> None:
        if not self.local():
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        run, fork = (int(query[k][0]) if k in query else None for k in ("run", "fork"))
        seen = query.get("seen", [""])[0]
        if url.path == "/":
            self.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/state":
            self.reply(lambda: hub.state(run, fork, seen))
        elif (found := re.fullmatch(r"/api/files/(\w+)", url.path)) and (
            file := hub.files.get(found[1])
        ):
            self.send(200, file[1], file[0])
        elif found := re.fullmatch(r"/api/calls/(\d+)", url.path):
            number = int(found[1])
            chosen = -1 if run is None else run
            self.reply(lambda: hub.recorded(chosen, number))
        else:
            self.send(404, b"{}")

    def do_POST(self) -> None:
        raw = self.body()
        if not self.local():
            return
        if self.headers.get("content-type") != "application/json":
            self.send(415, b"{}")
            return
        action = self.path.removeprefix("/api/")
        self.reply(lambda: hub.act(action, json.loads(raw)))


class Quiet(socketserver.BaseServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        """A page or an agent that went away is no fault."""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


class Tcp(Quiet, socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class Unix(Quiet, socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main() -> None:
    path = IPC / "hagent.sock"
    path.unlink(missing_ok=True)
    servers = [
        Unix(str(path), ChannelHandler),
        Tcp(("127.0.0.1", 3180), ModelHandler),
        Tcp(("0.0.0.0", 8000), PageHandler),  # noqa: S104 - compose binds 127.0.0.1
    ]
    print(f"playground: open http://127.0.0.1:{PORT}")
    for server in servers[1:]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    servers[0].serve_forever()


if __name__ == "__main__":
    main()
