"""The management API of the notes that an agent changed (design-machine section
5.19, TASK-291).

- ``GET /api/agents/<id>/notes/changes?before=&limit=``: the changes, the newest first,
  with the text before and after, and the text that HA has now.
- ``POST /api/agents/<id>/notes/changes/<change>/restore`` with ``{"seen"}``: a person
  puts the text before the change back. ``seen`` is the version of the text of now
  that the person saw.

The audit log is the store of the old texts (``tool_audit.previous``). A restore has an
audit row too, with the person, so a restore can be taken back in the same way.

An entity ID can go to another entity. So each row has the ``registry_key`` of its
thing, and a restore needs the same thing at the same ID (``_problem``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.common.people import person_fields, person_of
from hagent_app.ha.client import HAError
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.redact import clean, dumps_clean
from hagent_app.tools.audit import AuditCall
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.tools.notes import (
    kind_of,
    note_version,
    registry_key,
    sure_registry,
)
from hagent_app.tools.registry import RegistryUnavailableError
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.machine.ha_api import HAServices
    from hagent_app.storage import Database
    from hagent_app.tools.notes import NoteBook
    from hagent_app.tools.registry import HARegistry

BASE = "/api/agents/{agent_id:[a-f0-9]{32}}/notes/changes"
RESTORE = "notes.restore"
# The field of a change for the app only.
KEY = "_key"
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
# The tools stand literally in the query, so SQLite uses the index tool_audit_notes.
_ROWS = (
    "SELECT id, created_at, tool, request, previous, status, error FROM tool_audit"
    " WHERE agent_id = ? AND tool IN ('notes.set', 'notes.restore')"
    " AND decision = 'allowed'"
)
_ERRORS = {"conflict": 409, "invalid_note": 400}


def _change(row: sqlite3.Row) -> dict[str, Any]:
    request = json.loads(row["request"])
    previous = json.loads(row["previous"]) if row["previous"] else {}
    by_person = row["tool"] == RESTORE
    return {
        "id": row["id"],
        "at": row["created_at"],
        "target": request["target"],
        "kind": kind_of(request["target"]),
        "before": previous.get("note") or "",
        "after": request["text"],
        "by": "person" if by_person else "agent",
        "user_name": request.get("user_name") if by_person else None,
        "status": row["status"],
        "error": row["error"],
        KEY: request.get("registry_id"),
    }


def _problem(change: dict[str, Any], registry: HARegistry | None) -> str | None:  # noqa: PLR0911
    """Why the text before the change cannot go back now, or ``None``."""
    if change["status"] != "ok":
        return "This change did not succeed, so there is nothing to put back."
    key, target = change[KEY], change["target"]
    if key is None:
        return (
            "This entity has no entry in the registry of Home Assistant, so the app "
            "cannot know if the ID still belongs to the same entity."
        )
    if registry is None:
        return "The app has not loaded the registry of Home Assistant yet."
    try:
        found = sure_registry(registry, target)
    except (RegistryUnavailableError, ScopeDeniedError) as err:
        return f"The app does not know now which thing has this ID: {err}."
    if registry_key(found, target) == key:
        return None
    now = next((e.entity_id for e in found.entities.values() if e.id == key), None)
    if now is not None:
        return f"The entity has the ID {now} now. Change its note in Home Assistant."
    return "Home Assistant does not have this entity or device any more."


class NoteApi:
    """``parts`` gives the app services and the database, or ``None`` while the
    harness does not run. ``secrets`` gives the values that no answer shows. A
    restore writes the stored text, and its version is the one of the real text."""

    def __init__(
        self,
        parts: Callable[[], tuple[HAServices, Database] | None],
        secrets: Callable[[], Iterable[str]],
    ) -> None:
        self._parts = parts
        self._secrets = secrets

    def _answer(self, data: dict[str, Any]) -> web.Response:
        return json_response(text=dumps_clean(data, self._secrets()))

    def _error(self, status: int, code: str, message: str) -> ApiError:
        """An error with a text that can name a note."""
        return ApiError(status, code, clean(message, self._secrets()))

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(BASE, self._list),
            web.post(BASE + "/{change:[0-9]{1,18}}/restore", self._restore),
        ]

    async def _agent(self, request: web.Request) -> tuple[Agent, HAServices, Database]:
        parts = self._parts()
        if parts is None:
            msg = "the machine harness does not run"
            raise ApiError(503, "harness_unavailable", msg)
        services, db = parts
        agent = await services.reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "not_found", "no machine agent with this ID")
        return agent, services, db

    @staticmethod
    def _book(services: HAServices) -> NoteBook | None:
        executor = services.executor()
        return None if executor is None else executor.env.notes

    async def _list(self, request: web.Request) -> web.Response:
        agent, services, db = await self._agent(request)
        limit = _number(request, "limit") or DEFAULT_LIMIT
        before = _number(request, "before")
        size = min(limit, MAX_LIMIT)

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            sql = _ROWS
            args: list[Any] = [agent.id]
            if before is not None:
                sql += " AND id < ?"
                args.append(before)
            rows = conn.execute(f"{sql} ORDER BY id DESC LIMIT ?", (*args, size + 1))
            return [_change(row) for row in rows]

        found = await db.run(run)
        items = found[:size]
        book = self._book(services)
        notes, good = (None, False) if book is None else await book.read()
        for item in items:
            # The text of now is only for a person who can act on it.
            item["now"] = None
            item["problem"] = _problem(item, services.registry())
            key = item.pop(KEY)
            if item["problem"] is not None:
                continue
            if notes is None or not good or book is None or not book.available:
                item["problem"] = "The app cannot read the notes of Home Assistant now."
                continue
            texts = notes.entities if item["kind"] == "entity" else notes.devices
            text = texts.get(item["target"], "")
            item["now"] = {"text": text, "version": note_version(key, text)}
        return self._answer(
            {
                "items": items,
                "next_before": items[-1]["id"] if len(found) > size else None,
            }
        )

    async def _restore(self, request: web.Request) -> web.Response:
        agent, services, db = await self._agent(request)
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) != {"seen"}:
            raise ApiError(400, "bad_request", 'the body must be {"seen": <version>}')
        change = int(request.match_info["change"])

        def run(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = conn.execute(f"{_ROWS} AND id = ?", (agent.id, change)).fetchone()
            return None if row is None else _change(row)

        found = await db.run(run)
        if found is None:
            raise ApiError(404, "not_found", "no change of a note with this ID")
        book, audit = self._book(services), services.audit()
        if book is None or audit is None:
            raise ApiError(503, "not_ready", "the tools do not run yet")

        async def check() -> None:
            problem = _problem(found, services.registry())
            if problem is not None:
                raise StoreError("not_restorable", problem)

        target, text, key = found["target"], found["before"], found[KEY]
        call = AuditCall(
            agent.id,
            agent.version,
            None,
            RESTORE,
            "person",
            {
                "target": target,
                "text": text,
                "registry_id": key,
                "change": change,
                **person_fields(person_of(request)),
            },
        )
        try:
            await check()
            now = await book.now(target)
            row = await audit.begin(
                call,
                previous={"note": now},
                previous_note="the note before a person restored it",
            )
            try:
                context_id = await book.change(
                    target, text, str(body["seen"]), key, check
                )
            except (StoreError, HAError, TimeoutError) as err:
                await audit.finish(row, "error", error=str(err))
                raise
            await audit.finish(row, "ok", context_id=context_id)
        except ToolUnavailableError as err:
            raise self._error(409, "notes_unavailable", str(err)) from err
        except StoreError as err:
            status = _ERRORS.get(err.code, 409)
            raise self._error(status, err.code, err.message) from err
        except (HAError, TimeoutError) as err:
            msg = f"Home Assistant did not take the note: {err}"
            raise self._error(502, "ha_error", msg) from err
        return self._answer({"text": text, "version": note_version(key, text)})


def _number(request: web.Request, name: str) -> int | None:
    text = request.query.get(name)
    if text is None:
        return None
    if not (text.isascii() and text.isdigit() and 0 < len(text) <= 18 and int(text)):  # noqa: PLR2004
        raise ApiError(400, "bad_request", f"{name} is a number from 1")
    return int(text)
