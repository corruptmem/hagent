"""The management routes of the machine chat (design-machine section 18,
TASK-210.16).

- ``GET api/agents/{id}/machine/chat``: the chat entries, newest first.
- ``POST api/agents/{id}/machine/messages/{message_id}/answer``: the
  answer of the operator to a question.
- ``GET api/agents/{id}/machine/inbox``: the inbox items.
- ``POST api/agents/{id}/machine/inbox/{item_id}/remove``: the operator
  removes a waiting item, and the agent never gets it (TASK-210.26).
- ``POST api/agents/{id}/machine/inbox/{item_id}/stop``: the operator stops
  the turn of an item that the agent has (TASK-293.1).
- ``POST api/agents/{id}/machine/inbox/{item_id}/resend``: the operator sends
  a failed item again (TASK-293.7).
- ``GET api/agents/{id}/machine/problems``: what stops the model calls of
  the agent, and the number of the waiting items (section 18.8).
- ``GET api/agents/{id}/machine/options``: the message options.
- ``GET api/agents/{id}/machine/requests`` and ``POST
  .../requests/{request_id}/approve``, ``.../deny`` and ``.../undo``: the
  harness requests, their decisions (section 5.10, TASK-210.17) and the
  undo of a decision (TASK-210.42).
- ``POST api/agents/{id}/machine/files``, ``GET .../files/{file_id}``: the
  attachments of operator messages.

The ``IngressGuard`` middleware checks every request first, as for every
other management route. An unknown agent answers 404 ``agent_not_found``,
an agent of another harness 404 ``not_found``.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from aiohttp import BodyPartReader, web

from hagent_app.agents.models import AgentError
from hagent_app.common.people import person_of
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine import chat_reads, grants
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine import messages as message_rows
from hagent_app.machine import requests as request_rows
from hagent_app.machine.decisions import ALWAYS, DURATIONS
from hagent_app.machine.files import FileError
from hagent_app.machine.grants import RequestError
from hagent_app.machine.inbox import InboxError
from hagent_app.machine.messages import MessageError
from hagent_app.machine.trace_view import Records, records_of, turn_json
from hagent_app.redact import dumps_clean

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.chat.component import ChatComponent
    from hagent_app.machine.component import MachineComponent
    from hagent_app.machine.decisions import RequestDecisions

_AGENT = "{agent_id:[a-f0-9]{32}}"
_BASE = f"/api/agents/{_AGENT}/machine"
_REQUEST = f"{_BASE}/requests/{{request_id:req-[0-9a-f]{{32}}}}"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_LIMIT = re.compile(r"[0-9]{1,3}")
_CURSOR = re.compile(r"[0-9T:.+-]{10,40}~(post-[0-9a-f]{32}|inbox-[0-9]{20})")
# The inboxes that the inbox list counts. A loop in the machine can make many.
MAX_COUNTED_INBOXES = 50
# The values of ``state`` of the inbox list: one state, or a group.
ITEM_STATES: dict[str, tuple[str, ...]] = {
    **{state: (state,) for state in (*inbox_rows.WAITING, *inbox_rows.ENDED)},
    "waiting": inbox_rows.WAITING,
    "ended": inbox_rows.ENDED,
}
_STATUS = {
    "not_found": 404,
    "bad_request": 400,
    "conflict": 409,
    "agent_off": 409,
    "not_removable": 409,
    "inbox_full": 409,
    "expired": 409,
    "too_large": 413,
    "rate_limited": 429,
    "ha_unavailable": 503,
    "machine_unavailable": 503,
    "upstream_error": 502,
    # The codes of a definition save (``AgentError``, TASK-210.17).
    "agent_not_found": 404,
    "version_conflict": 409,
    "definition_invalid": 422,
}


def _error(
    err: MessageError | FileError | RequestError | AgentError | InboxError,
) -> ApiError:
    details = err.details if isinstance(err, AgentError) else None
    return ApiError(_STATUS.get(err.code, 400), err.code, err.message, details)


def _trace_id(item: inbox_rows.Item | None, trace: dict[str, Any] | None) -> str | None:
    """The trace of an agent message, else the trace of its item."""
    if trace:
        return str(trace["trace_id"])
    return None if item is None else item.trace_id


def _turn(
    item: inbox_rows.Item | None,
    trace: dict[str, Any] | None,
    records: dict[str, Records],
) -> dict[str, Any]:
    """The ``turn`` of an agent message (section 18.2)."""
    trace_id = _trace_id(item, trace)
    return turn_json(trace_id, item, records.get(trace_id) if trace_id else None)


def chat_entries(
    conn: sqlite3.Connection,
    agent_id: str,
    before: tuple[str, str] | None,
    limit: int,
    *,
    agent_on: bool = True,
) -> dict[str, Any]:
    """One page of the chat entries, newest first (section 18.2)."""
    rows = message_rows.chat_rows(
        conn,
        agent_id,
        after=None,
        before=before,
        limit=limit + 1,
        newest_first=True,
        for_agent=False,
    )
    more = len(rows) > limit
    rows = rows[:limit]
    items: dict[str, inbox_rows.Item | None] = {}

    def item_of(ident: Any) -> inbox_rows.Item | None:
        if not isinstance(ident, str) or ident == message_rows.AGENT_STARTED:
            return None
        if ident not in items:
            items[ident] = inbox_rows.get_item(conn, agent_id, ident)
        return items[ident]

    # The cost and the times of each turn come from the app records of its
    # trace, never from a span (section 18.2).
    records = records_of(
        conn,
        agent_id,
        [
            trace_id
            for r in rows
            if (trace_id := _trace_id(item_of(r.get("started_by")), r.get("trace")))
        ],
    )
    # The loop takes the cursor out of each row, so read it first.
    next_cursor = rows[-1]["cursor"] if more and rows else None
    entries: list[dict[str, Any]] = []
    for row in rows:
        cursor = row.pop("cursor")
        if row["role"] in {"operator", "program"}:
            row["failed"] = row.get("item_state") == "failed"
            item = item_of(row["id"])
            row["removed"] = item is not None and item.removed
            stop = inbox_rows.NO_STOP if item is None else item.stop_json()
            row.update(stop)
            if row["kind"] == "message":
                # The labels of the send time (TASK-292.13).
                row["chips"] = [] if item is None else item.data.get("chips") or []
            row["resendable"] = agent_on and item is not None and item.no_resend is None
            entries.append({"type": "message", "cursor": cursor, **row})
            continue
        item = item_of(row.get("started_by"))
        turn = _turn(item, row.get("trace"), records)
        request = row.get("request_id")
        if request is not None:
            # The app card of a harness request is one ``request`` entry.
            # The handler adds the names and the grant.
            found = request_rows.of_card(conn, agent_id, request)
            if found is not None:
                entries.append(
                    {
                        "type": "request",
                        "cursor": cursor,
                        **found,
                        "notice": row["notice"],
                        "notice_to": row["notice_to"],
                        "turn": turn,
                    }
                )
        elif row["kind"] == "step":
            entries.append(
                {
                    "type": "step",
                    "cursor": cursor,
                    "id": row["id"],
                    "text": row["text"],
                    "at": row["created_at"],
                    "trace": row["trace"],
                    "turn": turn,
                }
            )
        else:
            entries.append({"type": "message", "cursor": cursor, **row, "turn": turn})
    page = {"entries": entries, "next_cursor": next_cursor}
    if before is None:
        # What a person read who saw this page (``chats_api.py``).
        page["read_to"] = chat_reads.last_position(conn, agent_id)
    return page


class MachineChatApi:
    """The routes. ``machine`` serves the services; ``chat`` takes the
    answer of a question as a chat message (section 5.7.4). ``decisions``
    approves and denies the harness requests: no other object holds it."""

    def __init__(
        self,
        machine: MachineComponent,
        chat: ChatComponent,
        *,
        decisions: RequestDecisions | None = None,
        secrets: Callable[[], list[str]] = list,
    ) -> None:
        self._machine = machine
        self._chat = chat
        self._decisions = decisions
        self._secrets = secrets

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(f"{_BASE}/chat", self.chat),
            web.get(f"{_BASE}/panel-values", self.panel_values),
            web.post(
                f"{_BASE}/messages/{{message_id:post-[0-9a-f]{{32}}}}/panel-action",
                self.panel_action,
            ),
            web.post(
                f"{_BASE}/messages/{{message_id:post-[0-9a-f]{{32}}}}/answer",
                self.answer,
            ),
            web.get(f"{_BASE}/requests", self.requests),
            web.get(f"{_REQUEST}/content", self.content),
            web.post(f"{_REQUEST}/approve", self.approve),
            web.post(f"{_REQUEST}/deny", self.deny),
            web.post(f"{_REQUEST}/undo", self.undo),
            web.post(f"{_REQUEST}/release", self.release),
            web.post(f"{_REQUEST}/activate", self.activate),
            web.get(f"{_BASE}/inbox", self.inbox),
            web.post(
                f"{_BASE}/inbox/{{item_id:inbox-[0-9]{{1,18}}}}/remove",
                self.remove_item,
            ),
            web.post(
                f"{_BASE}/inbox/{{item_id:inbox-[0-9]{{1,18}}}}/stop",
                self.stop_item,
            ),
            web.post(
                f"{_BASE}/inbox/{{item_id:inbox-[0-9]{{1,18}}}}/resend",
                self.resend_item,
            ),
            web.get(f"{_BASE}/models", self.models),
            web.get(f"{_BASE}/problems", self.problems),
            web.get(f"{_BASE}/options", self.options),
            web.post(f"{_BASE}/files", self.upload),
            web.get(f"{_BASE}/files/{{file_id:file-[0-9a-f]{{32}}}}", self.download),
        ]

    # ------------------------------------------------------------ helpers

    def _json(self, data: Any, status: int = 200) -> web.Response:
        text = dumps_clean(data, self._secrets())
        return json_response(text=text, status=status)

    async def _machine_agent(self, request: web.Request) -> Agent:
        agent = await self._chat.agent(request.match_info["agent_id"])
        if not MACHINE.owns(agent.definition):
            raise ApiError(404, "not_found", "the agent is not a machine agent")
        return agent

    async def _agent(self, request: web.Request) -> str:
        return (await self._machine_agent(request)).id

    def _parts(self) -> MachineComponent:
        machine = self._machine
        if machine.messages is None or machine.inbox is None:
            raise ApiError(503, "not_ready", "the machine harness does not run")
        return machine

    @staticmethod
    def _limit(request: web.Request) -> int:
        raw = request.query.get("limit", str(DEFAULT_LIMIT))
        if not _LIMIT.fullmatch(raw) or not 1 <= int(raw) <= MAX_LIMIT:
            raise ApiError(400, "invalid_query", f"limit must be 1 to {MAX_LIMIT}")
        return int(raw)

    # ------------------------------------------------------------ routes

    async def chat(self, request: web.Request) -> web.Response:
        """GET: one page of the chat entries, newest first."""
        agent = await self._machine_agent(request)
        agent_id = agent.id
        self._parts()
        limit = self._limit(request)
        before = None
        cursor = request.query.get("before")
        if cursor is not None:
            if not _CURSOR.fullmatch(cursor):
                raise ApiError(400, "invalid_query", "before must be a cursor")
            at, _, ident = cursor.partition("~")
            before = (at, ident)
        page = await self._chat.db().run(
            lambda c: chat_entries(c, agent_id, before, limit, agent_on=agent.enabled)
        )
        messages = self._machine.messages
        for entry in page["entries"]:
            if messages is not None:
                messages.live.for_reader(entry)
            if entry.get("panel"):
                entry["panel_sender"] = agent.name
                entry["panel_enabled"] = agent.enabled
            if entry.get("view"):
                entry["view"]["sender"] = agent.name
        cards = [e for e in page["entries"] if e["type"] == "request"]
        if cards and self._decisions is not None:
            ready = iter(await self._decisions.for_ui(agent, cards))
            page["entries"] = [
                next(ready) if e["type"] == "request" else e for e in page["entries"]
            ]
        return self._json({"agent_id": agent_id, **page})

    # ------------------------------------------------------------ requests

    def _decider(self) -> RequestDecisions:
        self._parts()
        if self._decisions is None:
            raise ApiError(503, "not_ready", "the machine harness does not run")
        return self._decisions

    async def requests(self, request: web.Request) -> web.Response:
        """GET: the harness requests with the names and the grant."""
        agent = await self._machine_agent(request)
        decisions = self._decider()
        state = request.query.get("state", "open")
        if state not in ("open", "all"):
            raise ApiError(400, "invalid_query", "state must be open or all")
        found = await self._chat.db().run(
            lambda c: request_rows.list_rows(c, agent.id, open_only=state == "open")
        )
        return self._json({"requests": await decisions.for_ui(agent, found)})

    @staticmethod
    async def _decision_body(request: web.Request, fields: set[str]) -> dict[str, Any]:
        body = await read_json(request) if request.can_read_body else {}
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "the body must be an object")
        if unknown := sorted(set(body) - fields):
            raise ApiError(400, "bad_request", f"unknown field {unknown[0]!r}")
        return body

    async def approve(self, request: web.Request) -> web.Response:
        """POST: approve a request or a part of it. ``dry_run`` returns the
        grant and saves nothing."""
        agent = await self._machine_agent(request)
        decisions = self._decider()
        body = await self._decision_body(
            request,
            {
                "note",
                "subset",
                "dry_run",
                "base_version",
                "base_limits",
                "digest",
                "duration",
            },
        )
        if "digest" in body:
            return await self._approve_change(request, agent, body)
        dry_run, base = body.get("dry_run", False), body.get("base_version")
        if not isinstance(dry_run, bool):
            raise ApiError(400, "bad_request", "dry_run must be true or false")
        if base is not None and (not isinstance(base, int) or isinstance(base, bool)):
            raise ApiError(400, "bad_request", "base_version must be an integer")
        name = body.get("duration", ALWAYS)
        if not isinstance(name, str) or name not in DURATIONS:
            names = ", ".join(repr(n) for n in DURATIONS)
            raise ApiError(400, "bad_request", f"duration is one of {names}")
        duration = DURATIONS[name]
        ident = request.match_info["request_id"]
        # Only a missing subset is the whole request. A null is a wrong one.
        part = {k: body[k] for k in ("subset",) if k in body}
        try:
            note = grants.parse_note(body.get("note"))
            if dry_run:
                return self._json(
                    await decisions.preview(agent.id, ident, **part, duration=duration)
                )
            if base is None:
                raise ApiError(
                    400,
                    "bad_request",
                    "base_version is required: the base_version of the grant that "
                    "the operator saw",
                )
            found = await decisions.approve(
                agent.id,
                ident,
                person=person_of(request),
                note=note,
                base_version=base,
                base_limits=body.get("base_limits"),
                duration=duration,
                **part,
            )
        except (RequestError, AgentError) as err:
            raise _error(err) from None
        return self._json((await decisions.for_ui(agent, [found]))[0])

    async def _approve_change(
        self, request: web.Request, agent: Agent, body: dict[str, Any]
    ) -> web.Response:
        """Approve a change of an automation or of config files. ``digest`` names
        the content that the person saw (TASK-290, TASK-300)."""
        decisions, seen = self._decider(), body["digest"]
        if not isinstance(seen, str) or not seen or set(body) - {"note", "digest"}:
            msg = "a change takes the fields digest and note"
            raise ApiError(400, "bad_request", msg)
        try:
            found = await decisions.approve_change(
                agent.id,
                request.match_info["request_id"],
                person=person_of(request),
                note=grants.parse_note(body.get("note")),
                digest=seen,
            )
        except (RequestError, AgentError) as err:
            raise _error(err) from None
        return self._json((await decisions.for_ui(agent, [found]))[0])

    async def content(self, request: web.Request) -> web.Response:
        """GET: the difference of a change of an automation or of config files."""
        agent = await self._machine_agent(request)
        try:
            found = await self._decider().content(
                agent.id, request.match_info["request_id"]
            )
        except RequestError as err:
            raise _error(err) from None
        return self._json(found)

    async def release(self, request: web.Request) -> web.Response:
        """POST: end the wait for the answer of HA about a change."""
        agent = await self._machine_agent(request)
        decisions = self._decider()
        body = await self._decision_body(request, {"operation"})
        operation = body.get("operation")
        if not isinstance(operation, str) or not operation:
            msg = "operation is required: the operation that the operator saw"
            raise ApiError(400, "bad_request", msg)
        try:
            found = await decisions.release(
                agent.id, request.match_info["request_id"], operation
            )
        except RequestError as err:
            raise _error(err) from None
        return self._json((await decisions.for_ui(agent, [found]))[0])

    async def activate(self, request: web.Request) -> web.Response:
        """POST: make a written change of config files active (TASK-300):
        ``{"action": "reload"}``, or ``{"action": "restart", "confirm": true}``
        for a restart of HA."""
        agent = await self._machine_agent(request)
        decisions = self._decider()
        body = await self._decision_body(request, {"action", "confirm"})
        action = body.get("action")
        if action not in ("reload", "restart"):
            raise ApiError(400, "bad_request", "action is reload or restart")
        if action == "restart" and body.get("confirm") is not True:
            msg = "a restart of Home Assistant needs confirm: true"
            raise ApiError(400, "bad_request", msg)
        try:
            found = await decisions.activate(
                agent.id,
                request.match_info["request_id"],
                person=person_of(request),
                restart=action == "restart",
            )
        except (RequestError, AgentError) as err:
            raise _error(err) from None
        return self._json((await decisions.for_ui(agent, [found]))[0])

    async def deny(self, request: web.Request) -> web.Response:
        """POST: deny a request. The definition does not change."""
        agent = await self._machine_agent(request)
        decisions = self._decider()
        body = await self._decision_body(request, {"note"})
        try:
            found = await decisions.deny(
                agent.id,
                request.match_info["request_id"],
                person=person_of(request),
                note=grants.parse_note(body.get("note")),
            )
        except RequestError as err:
            raise _error(err) from None
        return self._json((await decisions.for_ui(agent, [found]))[0])

    async def undo(self, request: web.Request) -> web.Response:
        """POST: undo the decision on a request (TASK-210.42). An undo of a
        grant takes the scope back through a new definition version."""
        agent = await self._machine_agent(request)
        decisions = self._decider()
        body = await self._decision_body(request, {"decided_at", "entity_id"})
        decided_at = body.get("decided_at")
        if not isinstance(decided_at, str) or not decided_at:
            msg = "decided_at is required: the decision.at that the operator saw"
            raise ApiError(400, "bad_request", msg)
        target = {k: body[k] for k in ("entity_id",) if k in body}
        if not isinstance(target.get("entity_id"), str | None):
            raise ApiError(400, "bad_request", "entity_id must be a string or null")
        try:
            found = await decisions.undo(
                agent.id,
                request.match_info["request_id"],
                person=person_of(request),
                decided_at=decided_at,
                target=target,
            )
        except (RequestError, AgentError) as err:
            raise _error(err) from None
        return self._json((await decisions.for_ui(agent, [found]))[0])

    # ------------------------------------------------------------ chat

    async def panel_values(self, request: web.Request) -> web.WebSocketResponse:
        """One private subscription for the visible components of this chat."""
        agent = await self._agent(request)
        stream = self._parts().panel_values
        if stream is None:
            raise ApiError(503, "not_ready", "the machine harness does not run")
        return await stream.serve(request, agent, self._secrets)

    async def panel_action(self, request: web.Request) -> web.Response:
        agent = await self._machine_agent(request)
        messages = self._parts().messages
        assert messages is not None  # noqa: S101 - _parts checks it
        try:
            item = await messages.panel_action(
                agent.id,
                request.match_info["message_id"],
                await read_json(request),
                person_of(request),
                enabled=agent.enabled,
            )
        except (MessageError, InboxError) as err:
            raise _error(err) from None
        return self._json({"item_id": item}, 202)

    async def answer(self, request: web.Request) -> web.Response:
        """POST: the answer of the operator to a question."""
        agent_id = await self._agent(request)
        machine = self._parts()
        messages = machine.messages
        assert messages is not None  # noqa: S101 - _parts checks it
        body = await read_json(request)
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "the body must be an object")
        message_id = request.match_info["message_id"]
        person = person_of(request)
        try:
            question, choice = await messages.claim_answer(
                agent_id,
                message_id,
                body.get("choice"),
                body.get("text"),
                person=person,
            )
        except MessageError as err:
            raise _error(err) from None
        extra = body.get("text") or None
        text = choice["label"] + (f"\n\n{extra}" if extra else "")
        try:
            sent = await self._chat.send(
                agent_id,
                text,
                person=person,
                machine={
                    "answer": {
                        "message_id": message_id,
                        "title": question.get("title"),
                        "choice": choice,
                        "text": extra,
                    },
                },
            )
        except BaseException:
            await messages.unclaim_answer(agent_id, message_id)
            raise
        found = await messages.answered(
            agent_id, message_id, sent["invocation_id"], text, person=person
        )
        return self._json(found)

    async def inbox(self, request: web.Request) -> web.Response:
        """GET: one page of the inbox items of the agent, newest first, and the
        waiting items of each inbox."""
        agent = await self._machine_agent(request)
        agent_id = agent.id
        self._parts()
        state = request.query.get("state")
        if state is not None and state not in ITEM_STATES:
            raise ApiError(400, "invalid_query", "state is not an item state")
        states = (
            (*inbox_rows.WAITING, *inbox_rows.ENDED)
            if state is None
            else ITEM_STATES[state]
        )
        cursor = request.query.get("before")
        before = None if cursor is None else inbox_rows.parse_item_id(cursor)
        if cursor is not None and before is None:
            raise ApiError(400, "invalid_query", "before must be an item ID")
        limit = self._limit(request)
        items, (counts, more) = await self._chat.db().run(
            lambda c: (
                inbox_rows.list_items(
                    c, agent_id, states=states, limit=limit + 1, before=before
                ),
                inbox_rows.waiting_counts(c, agent_id, MAX_COUNTED_INBOXES),
            )
        )
        page = items[:limit]
        return self._json(
            {
                "items": [i.for_operator(agent_on=agent.enabled) for i in page],
                "next_cursor": page[-1].id if len(items) > limit else None,
                "inboxes": [{"inbox": name, "waiting": n} for name, n in counts],
                "more_inboxes": more,
            }
        )

    async def remove_item(self, request: web.Request) -> web.Response:
        """POST: remove an item that waits for the agent."""
        agent_id = await self._agent(request)
        inbox = self._parts().inbox
        assert inbox is not None  # noqa: S101 - _parts checks it
        try:
            item = await inbox.remove(
                agent_id, request.match_info["item_id"], person=person_of(request)
            )
        except InboxError as err:
            raise _error(err) from None
        return self._json(item.for_operator())

    async def stop_item(self, request: web.Request) -> web.Response:
        """POST: stop the turn of an item that the agent has."""
        agent_id = await self._agent(request)
        machine = self._parts()
        assert machine.messages is not None  # noqa: S101 - _parts checks it
        try:
            item = await machine.messages.stop_turn(
                agent_id, request.match_info["item_id"], person_of(request)
            )
        except InboxError as err:
            raise _error(err) from None
        return self._json(item.for_operator())

    async def resend_item(self, request: web.Request) -> web.Response:
        """POST: send a failed item again. The answer is the new item."""
        agent = await self._machine_agent(request)
        machine = self._parts()
        if not agent.enabled:
            raise ApiError(409, "agent_off", "the agent is off: turn it on first")
        try:
            item = await machine.resend(agent.id, request.match_info["item_id"])
        except InboxError as err:
            # Each refusal but ``not_found`` is about the state of now.
            status = 404 if err.code == "not_found" else 409
            raise ApiError(status, err.code, err.message) from None
        return self._json(item.for_operator())

    async def models(self, request: web.Request) -> web.Response:
        """GET: the model permissions and current state of this machine."""
        agent = await self._machine_agent(request)
        machine = self._parts()
        facts = await machine.model_facts(agent)
        return self._json(
            {
                "allowed_models": facts["allowed_models"],
                "model_problem": facts["model_problem"],
            }
        )

    async def problems(self, request: web.Request) -> web.Response:
        """GET: what stops the work of the agent now (section 18.8).
        ``waiting`` and ``last_read`` are about the inbox ``default``: the model
        of the agent takes its work from it."""
        agent = await self._machine_agent(request)
        waiting = await self._chat.db().run(
            lambda c: inbox_rows.waiting_count(c, agent.id)
        )
        machine = self._parts()
        found = await machine.problems(agent, waiting=waiting > 0)
        assert machine.inbox is not None  # noqa: S101 - _parts checks it
        last_read = machine.inbox.last_read(agent.id)
        return self._json(
            {
                "problems": [p.to_json() for p in found],
                "waiting": waiting,
                "hold": await machine.hold(agent, found),
                "last_read": None if last_read is None else last_read.isoformat(),
            }
        )

    async def options(self, request: web.Request) -> web.Response:
        """GET: the message options of the agent (section 5.7.7)."""
        agent_id = await self._agent(request)
        machine = self._parts()
        assert machine.options is not None  # noqa: S101 - started together
        found = await machine.options.get(agent_id)
        return self._json(found.to_json())

    async def upload(self, request: web.Request) -> web.Response:
        """POST: one file of the operator, ``multipart/form-data`` with one
        part ``file``."""
        agent_id = await self._agent(request)
        machine = self._parts()
        files = machine.files
        assert files is not None  # noqa: S101 - started together
        try:
            reader = await request.multipart()
        except ValueError, AssertionError:
            raise ApiError(
                400, "bad_request", "send multipart/form-data with a part 'file'"
            ) from None
        part = await reader.next()
        while part is not None and getattr(part, "name", None) != "file":
            part = await reader.next()
        if part is None or not isinstance(part, BodyPartReader):
            raise ApiError(400, "bad_request", "the body has no part 'file'")

        async def chunks() -> AsyncIterator[bytes]:
            while chunk := await part.read_chunk(64 * 1024):
                yield chunk

        try:
            ref = await files.store(
                agent_id,
                "operator",
                part.filename or "file",
                part.headers.get("Content-Type"),
                chunks(),
            )
        except FileError as err:
            raise _error(err) from None
        return self._json(ref, status=201)

    async def download(self, request: web.Request) -> web.StreamResponse:
        """GET: one file as a download. It never runs as a page on the
        origin of the UI (section 5.7.8)."""
        agent_id = await self._agent(request)
        machine = self._parts()
        files = machine.files
        assert files is not None  # noqa: S101 - started together
        try:
            found = await files.get(agent_id, request.match_info["file_id"])
        except FileError as err:
            raise _error(err) from None
        name = quote(str(found.ref["name"]), safe="")
        return web.FileResponse(
            found.path,
            headers={
                "Content-Type": str(found.ref["content_type"]),
                "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
            },
        )
