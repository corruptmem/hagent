"""The management routes of the list of chats (TASK-267.3).

- ``GET /api/chats``: the newest message and the unread count of each chat.
- ``POST /api/agents/<id>/machine/chat/read``: the person read the chat.

The reader is the person of the session, never a value of the request. With
the login off, all people are one reader (``chat_reads.py``).
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web

from hagent_app import json_text
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.login import person_of
from hagent_app.machine import chat_reads
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.live_texts import text_for_reader
from hagent_app.machine.messages import operator_json
from hagent_app.redact import forms, scrub

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.storage import Database

LIST_PATH = "/api/chats"
READ_PATH = "/api/agents/{agent_id:[a-f0-9]{32}}/machine/chat/read"
# The topic of the change event after a read. Not ``machine_chat``: this event
# loads each open chat again and wakes the link.
CHATS_TOPIC: Final = "chats"
MAX_PREVIEW = 200
HEADERS = {"Cache-Control": "no-store"}
# The operator can remove an item, so look at some of the newest.
_NEWEST_ITEMS = 5
_MAX_POSITION = 2**53


@dataclass(frozen=True, slots=True)
class Newest:
    """The newest message of a chat with its whole text. ``role`` is
    ``agent``, ``operator`` or ``app`` (the card of a request). ``state`` is the one of
    a message of the agent."""

    role: str
    text: str
    at: str
    state: str = "final"


def newest(conn: sqlite3.Connection, agent_id: str) -> Newest | None:
    """The newest message of the chat, or ``None``. A draft is not in it."""
    post = conn.execute(
        "SELECT o.at, p.text, m.request_id, m.state FROM machine_chat_order o"
        " JOIN machine_messages m ON m.id = o.message_id"
        " JOIN code_chat_posts p ON p.id = o.message_id"
        " WHERE o.agent_id = ? ORDER BY o.seq DESC LIMIT 1",
        (agent_id,),
    ).fetchone()
    found = None
    if post is not None:
        role = "agent" if post["request_id"] is None else "app"
        found = Newest(role, str(post["text"]), str(post["at"]), post["state"])
    ids = [
        int(r[0])
        for r in conn.execute(
            "SELECT id FROM machine_inbox WHERE agent_id = ?"
            " AND kind IN ('message', 'answer') ORDER BY id DESC LIMIT ?",
            (agent_id, _NEWEST_ITEMS),
        )
    ]
    items = inbox_rows.operator_items(conn, agent_id, ids)
    item = next((items[i] for i in ids if i in items and not items[i].removed), None)
    if item is None or (found is not None and found.at >= item.created_at):
        return found
    sent = operator_json(item)
    return Newest(str(sent["role"]), str(sent["text"]), item.created_at)


def preview(text: str, secret_forms: Iterable[str]) -> str:
    """The start of a text as one line. The secrets go first: a cut secret
    does not match any more."""
    line = " ".join(scrub(text, secret_forms).split())
    return line if len(line) <= MAX_PREVIEW else f"{line[: MAX_PREVIEW - 1]}…"


class ChatsApi:
    """The routes. ``parts`` gives the database and the agent reader, or
    ``None`` while the machine harness does not run. ``read`` publishes the
    change of a count for the agent ID."""

    def __init__(
        self,
        parts: Callable[[], tuple[Database, AgentReader] | None],
        read: Callable[[str], None],
        secrets: Callable[[], Iterable[str]] = list,
    ) -> None:
        self._parts = parts
        self._read = read
        self._secrets = secrets

    def routes(self) -> list[web.RouteDef]:
        return [web.get(LIST_PATH, self._list), web.post(READ_PATH, self._mark)]

    @staticmethod
    def _reader(request: web.Request) -> str:
        person = person_of(request)
        return chat_reads.ALL if person is None else person.id

    async def _list(self, request: web.Request) -> web.Response:
        parts = self._parts()
        if parts is None:
            # The agents list also shows with no machine harness.
            return json_response({"chats": []}, headers=HEADERS)
        db, agents = parts
        ids = [a.id for a in await agents.list_agents() if MACHINE.owns(a.definition)]
        reader = self._reader(request)

        def run(
            conn: sqlite3.Connection,
        ) -> tuple[dict[str, int], dict[str, Newest | None]]:
            return (
                chat_reads.unread_counts(conn, ids, reader),
                {agent_id: newest(conn, agent_id) for agent_id in ids},
            )

        unread, texts = await db.run(run)
        secrets = list(self._secrets())
        secret_forms = forms(secrets)

        def body() -> str:
            chats: list[dict[str, Any]] = []
            for agent_id in ids:
                last = texts[agent_id]
                text = ""
                if last is not None:
                    text = text_for_reader(last.text, last.state, secrets)
                chats.append(
                    {
                        "agent_id": agent_id,
                        "unread": unread[agent_id],
                        "newest": None
                        if last is None
                        else {
                            "role": last.role,
                            "text": preview(text, secret_forms),
                            "at": last.at,
                        },
                    }
                )
            return json_text.dumps({"chats": chats}, ensure_ascii=False)

        return json_response(text=await asyncio.to_thread(body), headers=HEADERS)

    async def _mark(self, request: web.Request) -> web.Response:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        db, agents = parts
        agent = await agents.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "agent_not_found", "no machine agent with this ID")
        body = await read_json(request)
        # An unknown field is an error, so no caller believes that it can name
        # the reader.
        if not isinstance(body, dict) or set(body) != {"to"}:
            raise ApiError(400, "bad_request", "the body is {to}")
        position = body["to"]
        if type(position) is not int or not 0 <= position <= _MAX_POSITION:
            raise ApiError(400, "bad_request", "to must be a read_to number of a chat")
        reader = self._reader(request)
        moved = await db.run(
            lambda c: chat_reads.mark_read(c, agent.id, reader, position)
        )
        if moved:
            self._read(agent.id)
        return json_response({"read": moved}, headers=HEADERS)
