"""The channel routes of the people, the messages, the pins, the inbox, the message
options and the attachments (design-machine sections 5.7.2 to 5.7.8).
``messages.py``, ``inbox.py``, ``options.py`` and ``files.py`` hold the
services.

Each handler takes the agent from the socket of the request
(``agent_of``), never from the request. So a message, a pin or an item of
another agent is ``not_found``.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from hagent_app.http.errors import json_response
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine import messages as message_rows
from hagent_app.machine import panels
from hagent_app.machine.bodies import read_json
from hagent_app.machine.files import FileError, Files, Stored
from hagent_app.machine.inbox import Inbox, InboxError, Item
from hagent_app.machine.messages import MessageError, Messages
from hagent_app.machine.options import Options, OptionsError

type ErrorResponse = Callable[..., web.Response]
type AgentOf = Callable[[web.Request], str]
type ResultProblem = Callable[[inbox_rows.Item, Any], str | None]
# Adds a password to the JSON form of an inbox item: agent ID and item.
type Reveal = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]

_INT = re.compile(r"[0-9]{1,6}")
_PIN = re.compile(r"[0-9a-f]{32}")
# The form of the kind of an inbox item.
_KIND = re.compile(r"[a-z_]{1,32}")

# The version of the message options in a query.
VERSION = re.compile(r"[0-9]{1,15}", re.ASCII)


class _BadQueryError(Exception):
    pass


def _int(request: web.Request, name: str, default: int, low: int, high: int) -> int:
    raw = request.query.get(name)
    if raw is None:
        return default
    if not _INT.fullmatch(raw) or not low <= int(raw) <= high:
        msg = f"{name} must be {low} to {high}"
        raise _BadQueryError(msg)
    return int(raw)


def _item_kind(request: web.Request) -> str | None:
    kind = request.query.get("kind")
    if kind is not None and not _KIND.fullmatch(kind):
        msg = "kind has 1 to 32 characters [a-z_]"
        raise _BadQueryError(msg)
    return kind


class MessageRoutes:
    """``/people``, ``/messages...``, ``/pins...`` and ``/inbox...``.

    ``error`` builds a hagent error response (``channel.channel_error``).
    ``problem`` checks the result of an invocation item (section 7.1).
    """

    def __init__(  # noqa: PLR0913 - the services of the routes
        self,
        messages: Messages,
        inbox: Inbox,
        error: ErrorResponse,
        agent_of: AgentOf,
        problem: ResultProblem,
        *,
        options: Options | None = None,
        files: Files | None = None,
        reveal: Reveal | None = None,
        before_delivery: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._messages = messages
        self._inbox = inbox
        self._error = error
        self._agent_of = agent_of
        self._problem = problem
        self._options = options
        self._files = files
        self._reveal = reveal
        self._before_delivery = before_delivery
        self._closing = False

    async def _close(self, _app: web.Application) -> None:
        self._closing = True

    def add(self, app: web.Application) -> None:
        r = app.router
        # The stop of a server waits for its open requests. An agent always
        # has a long poll open, so each poll must end at the stop.
        app.on_shutdown.append(self._close)
        if self._options is not None:
            r.add_get("/messages/options", self._get_options)
            r.add_put("/messages/options", self._put_options)
        if self._files is not None:
            r.add_post("/files", self._upload)
            r.add_get("/files/{id:file-[0-9a-f]{32}}", self._file)
            r.add_get(
                "/inbox/{item:inbox-[0-9]{1,18}}/files/{id:file-[0-9a-f]{32}}",
                self._item_file,
            )
        r.add_get("/people", self._people)
        r.add_get("/messages/panel-catalog", self._catalog)
        panel = "/messages/{id:post-[0-9a-f]{32}}/panel"
        r.add_put(panel, self._panel)
        r.add_patch(panel, self._panel)
        r.add_delete(panel, self._panel)
        r.add_post("/messages", self._post)
        r.add_get("/messages", self._read)
        r.add_get("/messages/{id:post-[0-9a-f]{32}}", self._get)
        r.add_patch("/messages/{id:post-[0-9a-f]{32}}", self._patch)
        r.add_post("/messages/{id:post-[0-9a-f]{32}}/pin", self._pin)
        r.add_delete("/messages/{id:post-[0-9a-f]{32}}/question", self._withdraw)
        r.add_get("/pins", self._pins)
        r.add_delete("/pins/{id}", self._unpin)
        r.add_get("/inboxes", self._inbox_list)
        r.add_get("/inbox", self._inbox_read)
        r.add_post("/inbox/items", self._add_item)
        r.add_post("/inbox/ack", self._ack)
        r.add_get("/inbox/{id:inbox-[0-9]{1,18}}", self._item)
        r.add_post("/inbox/{id:inbox-[0-9]{1,18}}/lease", self._renew)
        r.add_post("/inbox/{id:inbox-[0-9]{1,18}}/result", self._result)

    # ------------------------------------------------------------ helpers

    def _refused(
        self, err: MessageError | InboxError | OptionsError | FileError
    ) -> web.Response:
        retry = 60.0 if err.code == "rate_limited" else None
        return self._error(err.code, err.message, retry_after=retry)

    # ------------------------------------------------------------ people

    async def _people(self, _request: web.Request) -> web.Response:
        """The ID and the name only: an agent needs no more to name a
        person."""
        found = [{"id": p.id, "name": p.name} for p in self._messages.people()]
        return json_response({"people": found})

    # ------------------------------------------------------------ messages

    async def _catalog(self, _request: web.Request) -> web.Response:
        return json_response(
            {
                "format": 1,
                "catalog": panels.CATALOG,
                "limits": panels.LIMITS,
                "rules": panels.RULES,
            }
        )

    async def _panel(self, request: web.Request) -> web.Response:
        try:
            if request.method == "DELETE":
                body = {"revision": _int(request, "revision", 0, 1, 10**9)}
            else:
                body = await read_json(request)
            message = await self._messages.edit_panel(
                self._agent_of(request), request.match_info["id"], request.method, body
            )
        except _BadQueryError as err:
            return self._error("bad_request", str(err))
        except MessageError as err:
            return self._refused(err)
        return json_response(message)

    async def _post(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        try:
            message, created = await self._messages.post_once(
                self._agent_of(request), body, request.headers.get("traceparent")
            )
        except MessageError as err:
            return self._refused(err)
        return json_response(message, status=201 if created else 200)

    async def _patch(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        try:
            message = await self._messages.patch(
                self._agent_of(request),
                request.match_info["id"],
                body,
                request.headers.get("traceparent"),
            )
        except MessageError as err:
            return self._refused(err)
        return json_response(message)

    async def _get(self, request: web.Request) -> web.Response:
        try:
            message = await self._messages.get(
                self._agent_of(request), request.match_info["id"]
            )
        except MessageError as err:
            return self._refused(err)
        return json_response(message)

    async def _read(self, request: web.Request) -> web.Response:
        try:
            limit = _int(
                request,
                "limit",
                message_rows.DEFAULT_LIMIT,
                1,
                message_rows.MAX_LIMIT,
            )
        except _BadQueryError as err:
            return self._error("bad_request", str(err))
        try:
            found, after = await self._messages.read(
                self._agent_of(request), request.query.get("after"), limit
            )
        except MessageError as err:
            return self._refused(err)
        return json_response({"messages": found, "next": after})

    async def _pin(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        try:
            message = await self._messages.pin(
                self._agent_of(request), request.match_info["id"], body
            )
        except MessageError as err:
            return self._refused(err)
        return json_response(message)

    async def _withdraw(self, request: web.Request) -> web.Response:
        try:
            message = await self._messages.withdraw(
                self._agent_of(request), request.match_info["id"]
            )
        except MessageError as err:
            return self._refused(err)
        return json_response(message)

    async def _pins(self, request: web.Request) -> web.Response:
        found = await self._messages.open_pins(self._agent_of(request))
        return json_response({"pins": found})

    async def _unpin(self, request: web.Request) -> web.Response:
        pin_id = request.match_info["id"]
        if not _PIN.fullmatch(pin_id):
            return self._error("not_found", f"no pin {pin_id!r}")
        try:
            await self._messages.unpin(self._agent_of(request), pin_id, "agent")
        except MessageError as err:
            return self._refused(err)
        return web.Response(status=204)

    # ------------------------------------------------------------ inbox

    async def _inbox_read(self, request: web.Request) -> web.Response:
        try:
            inbox = inbox_rows.inbox_name(request.query.get("inbox"))
            wait = _int(request, "wait", 0, 0, inbox_rows.MAX_WAIT_SECONDS)
            limit = _int(
                request,
                "limit",
                inbox_rows.DEFAULT_READ_LIMIT,
                1,
                inbox_rows.MAX_READ_LIMIT,
            )
            lease = _int(
                request,
                "lease",
                inbox_rows.DEFAULT_LEASE_SECONDS,
                inbox_rows.MIN_LEASE_SECONDS,
                inbox_rows.MAX_LEASE_SECONDS,
            )
            kind = _item_kind(request)
        except (_BadQueryError, InboxError) as err:
            return self._error("bad_request", str(err))

        def alive() -> bool:
            transport = request.transport
            return not (self._closing or transport is None or transport.is_closing())

        agent_id = self._agent_of(request)
        try:
            found = await self._inbox.read(
                agent_id,
                wait=wait,
                limit=limit,
                lease=lease,
                alive=alive,
                inbox=inbox,
                kind=kind,
            )
        except InboxError as err:
            return self._refused(err)
        if found.items and self._before_delivery is not None:
            await self._before_delivery(agent_id)
        return json_response(
            {
                "items": [await self._shown(request, i) for i in found.items],
                "queued": found.queued,
                "dropped": found.dropped,
            }
        )

    async def _shown(self, request: web.Request, item: Item) -> dict[str, Any]:
        """The item as the agent sees it, with the password of a password input."""
        data = item.to_json()
        if self._reveal is None:
            return data
        return await self._reveal(self._agent_of(request), data)

    async def _add_item(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        try:
            receipt = await self._inbox.add_event(
                self._agent_of(request), inbox_rows.event_of(body)
            )
        except InboxError as err:
            return self._refused(err)
        return json_response(receipt.to_json(), status=201 if receipt.created else 200)

    async def _ack(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        ids = body.get("ids") if isinstance(body, dict) else None
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= inbox_rows.MAX_ACK_IDS
            or not all(isinstance(i, str) for i in ids)
        ):
            return self._error(
                "bad_request",
                f"ids must be a list of 1 to {inbox_rows.MAX_ACK_IDS} item IDs",
            )
        found = await self._inbox.ack(self._agent_of(request), ids)
        return json_response(
            {
                "acked": found.acked,
                "not_found": found.not_found,
                "refused": [r.to_json() for r in found.refused],
            }
        )

    async def _inbox_list(self, request: web.Request) -> web.Response:
        found = await self._inbox.list_inboxes(self._agent_of(request))
        return json_response(found)

    async def _item(self, request: web.Request) -> web.Response:
        item = await self._inbox.get_for_agent(
            self._agent_of(request), request.match_info["id"]
        )
        if item is None:
            return self._error("not_found", "no inbox item with this ID")
        return json_response(await self._shown(request, item))

    async def _renew(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        seconds = body.get("seconds") if isinstance(body, dict) else None
        low, high = inbox_rows.MIN_LEASE_SECONDS, inbox_rows.MAX_LEASE_SECONDS
        if (
            not isinstance(seconds, int)
            or isinstance(seconds, bool)
            or not low <= seconds <= high
        ):
            return self._error("bad_request", f"seconds must be {low} to {high}")
        try:
            item = await self._inbox.renew(
                self._agent_of(request), request.match_info["id"], seconds
            )
        except InboxError as err:
            return self._refused(err)
        return json_response(await self._shown(request, item))

    async def _result(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        if not isinstance(body, dict) or "result" not in body:
            return self._error("bad_request", 'send {"result": <JSON value>}')
        try:
            item = await self._inbox.result(
                self._agent_of(request),
                request.match_info["id"],
                body["result"],
                self._problem,
            )
        except InboxError as err:
            return self._refused(err)
        return json_response(await self._shown(request, item))

    # ------------------------------------------------------------ options

    async def _get_options(self, request: web.Request) -> web.Response:
        assert self._options is not None  # noqa: S101 - routes need it
        found = await self._options.get(self._agent_of(request))
        return json_response(found.to_json())

    async def _put_options(self, request: web.Request) -> web.Response:
        assert self._options is not None  # noqa: S101 - routes need it
        body = await read_json(request)
        given = request.query.get("if_version")
        if given is not None and not VERSION.fullmatch(given):
            return self._error("bad_request", "if_version must be a whole number")
        version = None if given is None else int(given)
        try:
            found = await self._options.put(self._agent_of(request), body, version)
        except OptionsError as err:
            return self._refused(err)
        return json_response(found.to_json())

    # ------------------------------------------------------------ files

    async def _upload(self, request: web.Request) -> web.Response:
        assert self._files is not None  # noqa: S101 - routes need it
        try:
            ref = await self._files.store(
                self._agent_of(request),
                "agent",
                request.query.get("name"),
                request.headers.get("Content-Type"),
                request.content.iter_chunked(64 * 1024),
            )
        except FileError as err:
            return self._refused(err)
        return json_response(ref, status=201)

    async def _file(self, request: web.Request) -> web.StreamResponse:
        assert self._files is not None  # noqa: S101 - routes need it
        try:
            found = await self._files.get(
                self._agent_of(request), request.match_info["id"], for_agent=True
            )
        except FileError as err:
            return self._refused(err)
        return _content(found)

    async def _item_file(self, request: web.Request) -> web.StreamResponse:
        assert self._files is not None  # noqa: S101 - routes need it
        try:
            found = await self._files.get(
                self._agent_of(request),
                request.match_info["id"],
                item=request.match_info["item"],
            )
        except FileError as err:
            return self._refused(err)
        return _content(found)


def _content(found: Stored) -> web.FileResponse:
    return web.FileResponse(
        found.path,
        headers={"Content-Type": str(found.ref["content_type"])},
    )
