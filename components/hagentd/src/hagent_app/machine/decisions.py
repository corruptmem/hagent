"""The decisions of the operator on harness requests (design-machine
sections 5.10 and 18.1, decision D8).

An approval saves the grant as a new definition version through
``AgentService.amend``. So this module reaches the writer of definitions.
Only the management API (``chat_api.py``) holds ``RequestDecisions``. The
channel, the machine component and the tools never get it: an agent has no
path to a decision (``components/hagentd/tests/test_machine_requests.py`` proves it).

One transaction holds the new version, the state of the request, the unpin
of the card and the inbox item. A failure of the save leaves the request
open. No step calls HA.

A request of the kind ``automation_change`` changes no definition:
``automation_decisions.py`` writes the automation into HA (TASK-290). Each kind
of such a change has its own ``ChangeDecisions``.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import AsyncIterator, Callable, Mapping
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents import store as agent_store
from hagent_app.agents.models import Agent, Amendment, DefinitionInvalidError
from hagent_app.common.people import Person
from hagent_app.machine import undo
from hagent_app.machine.automation_decisions import AutomationDecisions
from hagent_app.machine.file_decisions import FileDecisions
from hagent_app.machine.grants import MAX_VERSION_NOTE, HAView, RequestError
from hagent_app.machine.inbox import iso
from hagent_app.machine.limit_decisions import undo_limits, write_first
from hagent_app.machine.request_kinds import (
    CHANGE_KIND,
    CHANGE_KINDS,
    FILE_KIND,
    KINDS,
    RequestKind,
)
from hagent_app.machine.requests import (
    LIMITS,
    OPERATOR,
    UNDOABLE,
    Requests,
    access_of,
    end,
    find,
    find_open,
    is_change,
    kind_of,
    request_id,
    undo_row,
)
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.agents import AgentService
    from hagent_app.machine.component import MachineComponent


# The time that the operator gives to the hosts of an approval (TASK-293.16).
ALWAYS = "always"
DURATIONS: Mapping[str, timedelta | None] = {
    "1h": timedelta(hours=1),
    "1d": timedelta(days=1),
    ALWAYS: None,
}
# The ``subset`` of an approval that names no parts: the whole request. ``None``
# is a wrong subset, not this value.
WHOLE: Any = object()


def _problem(err: RequestError | DefinitionInvalidError) -> dict[str, Any]:
    """``grant_problem``: the error, with the first detail of a definition
    that is not valid, and its issue list."""
    message = err.message
    problem: dict[str, Any] = {"code": err.code, "message": message}
    if isinstance(err, DefinitionInvalidError) and err.details:
        detail = err.details[0]["msg"]
        if detail != message:
            message = f"{message}: {detail}"
        problem["message"] = message
        problem["details"] = err.details
    return problem


def _kind(row: sqlite3.Row) -> RequestKind[Any]:
    """The kind of a request whose approval changes the definition."""
    if is_change(row):
        msg = "approve a change with the digest of the content that you saw"
        raise RequestError("bad_request", msg)
    return KINDS[row["kind"]]


class ChangeDecisions(Protocol):
    """The decisions on one kind of change (``CardKind.writes``)."""

    async def shown(self, agent_id: str, ident: str) -> dict[str, Any]: ...

    def facts_for_ui(
        self, agent: Agent, facts: Mapping[str, Any]
    ) -> dict[str, Any]: ...

    async def approve(
        self,
        agent: Agent,
        ident: str,
        *,
        person: Person | None,
        note: str | None,
        seen: str,
    ) -> dict[str, Any]: ...

    async def undo(
        self,
        agent: Agent,
        decided: Callable[[sqlite3.Connection], sqlite3.Row],
        *,
        person: Person | None,
        target: Mapping[str, Any],
    ) -> dict[str, Any]: ...

    async def release(
        self, agent_id: str, ident: str, operation: str
    ) -> dict[str, Any]: ...


class RequestDecisions:
    """Approve and deny. ``service`` gives the writer of definitions."""

    def __init__(
        self, machine: MachineComponent, service: Callable[[], AgentService]
    ) -> None:
        self._machine = machine
        self._service = service

    def _requests(self) -> Requests:
        if self._machine.requests is None:
            raise RequestError("ha_unavailable", "the machine harness does not run")
        return self._machine.requests

    def _automations(self) -> AutomationDecisions:
        if self._machine.automations is None:
            raise RequestError("ha_unavailable", "the tools do not run")
        return AutomationDecisions(self._machine.automations)

    def _changes(self, kind: str) -> ChangeDecisions:
        """The decisions on the changes of this kind."""
        if kind == CHANGE_KIND.name:
            return self._automations()
        if kind == FILE_KIND.name:
            return self._files()
        raise RequestError("not_found", "the request has no change")

    def _files(self) -> FileDecisions:
        if self._machine.config_files is None:
            raise RequestError("ha_unavailable", "the tools do not run")
        return FileDecisions(self._machine.config_files)

    async def activate(
        self, agent_id: str, ident: str, *, person: Person | None, restart: bool
    ) -> dict[str, Any]:
        """Make a written change of config files active in HA: run its reload
        actions, or restart HA. Raise ``RequestError``."""
        agent = await self._service().get(agent_id)
        return await self._files().activate(
            agent, ident, person=person, restart=restart
        )

    async def _changes_of(self, agent_id: str, ident: str) -> ChangeDecisions:
        row = await self._requests().db.run(lambda c: find(c, agent_id, ident))
        return self._changes(row["kind"])

    async def content(self, agent_id: str, ident: str) -> dict[str, Any]:
        """The difference of a change, for the card."""
        return await (await self._changes_of(agent_id, ident)).shown(agent_id, ident)

    async def approve_change(
        self,
        agent_id: str,
        ident: str,
        *,
        person: Person | None,
        note: str | None,
        digest: str,
    ) -> dict[str, Any]:
        """Write the change of the request into HA. ``digest`` names the
        content that the person saw. Raise ``RequestError``."""
        agent = await self._service().get(agent_id)
        changes = await self._changes_of(agent_id, ident)
        return await changes.approve(
            agent, ident, person=person, note=note, seen=digest
        )

    async def release(
        self, agent_id: str, ident: str, operation: str
    ) -> dict[str, Any]:
        """End the wait for the answer of HA about a change. Raise
        ``RequestError``."""
        changes = await self._changes_of(agent_id, ident)
        return await changes.release(agent_id, ident, operation)

    @staticmethod
    def _granted(row: sqlite3.Row, subset: Any) -> tuple[Any, Any]:
        """The request and the part that the operator approves: two accesses
        of the kind."""
        kind, asked = _kind(row), access_of(row)
        if subset is WHOLE:
            return asked, asked
        return asked, kind.subset(subset, asked)

    def _grant(  # noqa: PLR0913, PLR0917 - the parts of one grant
        self,
        kind: RequestKind[Any],
        asked: Any,
        granted: Any,
        agent: Agent,
        view: HAView,
        until: datetime | None = None,
    ) -> dict[str, Any]:
        """The grant, after the outside check that the save also runs."""
        grant, definition = kind.merge_until(
            asked, granted, agent.definition, agent.version, view, until=until
        )
        self._service().check(definition)
        return grant.to_json()

    async def preview(
        self,
        agent_id: str,
        ident: str,
        subset: Any = WHOLE,
        *,
        duration: timedelta | None = None,
    ) -> dict[str, Any]:
        """The grant of an approval now (``dry_run``): ``grant``, or
        ``grant_problem`` when the definition would not be valid. It saves
        nothing. Raise ``RequestError`` as ``approve`` does."""
        requests = self._requests()
        view, now_dt = await self._view(agent_id, ident), requests.now()
        now, until = iso(now_dt), _end(now_dt, duration)
        agent = await self._service().get(agent_id)

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            row = find_open(conn, agent_id, ident, now)
            asked, granted = self._granted(row, subset)
            try:
                grant = self._grant(_kind(row), asked, granted, agent, view, until)
            except DefinitionInvalidError as err:
                return {"grant": None, "grant_problem": _problem(err)}
            return {"grant": grant, "grant_problem": None}

        return await requests.db.run(run)

    async def approve(  # noqa: PLR0913 - the parts of one decision
        self,
        agent_id: str,
        ident: str,
        *,
        person: Person | None,
        note: str | None,
        subset: Any = WHOLE,
        base_version: int,
        base_limits: Any = None,
        duration: timedelta | None = None,
    ) -> dict[str, Any]:
        """Save the grant and decide the request. ``base_version`` is the
        version of the grant that the operator saw, and ``base_limits`` its live
        limits (only for the kind ``limits``). Raise ``RequestError`` or
        an ``AgentError``; the request then stays open."""
        async with self._turn(agent_id, ident) as limits:
            return await self._approve(
                agent_id,
                ident,
                person=person,
                note=note,
                subset=subset,
                base_version=base_version,
                base_limits=base_limits if limits else None,
                duration=duration,
                limits=limits,
            )

    @contextlib.asynccontextmanager
    async def _turn(self, agent_id: str, ident: str) -> AsyncIterator[bool]:
        """A decision on limits has the lock of the machine from its reads to its
        save (TASK-301), and so has each other end of the request. Give true for such
        a request."""
        row = await self._requests().db.run(lambda c: find(c, agent_id, ident))
        if row["kind"] != LIMITS:
            yield False
            return
        async with self._machine.limits_turn(agent_id):
            yield True

    async def _approve(  # noqa: PLR0913 - the parts of one decision
        self,
        agent_id: str,
        ident: str,
        *,
        person: Person | None,
        note: str | None,
        subset: Any,
        base_version: int,
        base_limits: Any,
        duration: timedelta | None,
        limits: bool,
    ) -> dict[str, Any]:
        requests = self._requests()
        view, now = await self._view(agent_id, ident), requests.now()
        until = _end(now, duration)
        ends_at = None if until is None else iso(until)
        parts: dict[str, Any] = {}

        def change(conn: sqlite3.Connection, agent: Agent) -> Amendment:
            row = find_open(conn, agent_id, ident, iso(now))
            asked, granted = self._granted(row, subset)
            kind = _kind(row)
            _, definition = kind.merge_until(
                asked, granted, agent.definition, agent.version, view, until=until
            )
            parts.update(row=row, granted=granted, seen=agent.version)
            # A host that is open for longer keeps its time: then nothing ends here.
            changed = definition != agent.definition
            parts["ends_at"] = ends_at if changed else None
            parts["rest"] = kind.rest(asked, granted)
            facts = kind.facts(granted, agent.definition, agent.version, view)
            parts.update(facts=facts, definitions=(agent.definition, definition))
            note = kind.version_note(ident, asked, granted)
            if parts["ends_at"] is not None:
                note = f"{note} It ends at {ends_at}."[:MAX_VERSION_NOTE]
            return Amendment(definition, note, ident)

        def done(conn: sqlite3.Connection, version: int | None) -> dict[str, Any]:
            rest, end_time = parts["rest"], parts["ends_at"]
            whole = not rest
            extra = dict(parts["facts"] or {})
            if end_time is not None:
                extra["ends_at"] = end_time
            return end(
                conn,
                parts["row"],
                "approved" if whole else "partially_approved",
                by=OPERATOR,
                person=person,
                now=now,
                note=note,
                version=version,
                granted=parts["granted"],
                rest=rest,
                seen_version=parts["seen"],
                extra=extra or None,
            )

        amend = partial(
            self._service().amend,
            agent_id,
            change,
            person=person,
            base_version=base_version,
        )
        if limits:
            await write_first(self._machine, agent_id, amend, parts, seen=base_limits)
        found = await amend(done)
        if limits:
            await self._machine.limits_saved(agent_id)
        # The change event clears the scope cache too. This clear comes
        # first, so the agent has the new scope when it reads the decision.
        if self._machine.ha is not None:
            self._machine.ha.invalidate(agent_id)
        requests.ended(agent_id, found["state"], found["inbox"])
        return found

    async def deny(
        self, agent_id: str, ident: str, *, person: Person | None, note: str | None
    ) -> dict[str, Any]:
        """Deny the request. The definition does not change."""
        requests = self._requests()
        now = requests.now()

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                row = find_open(conn, agent_id, ident, iso(now))
                return end(
                    conn,
                    row,
                    "denied",
                    by=OPERATOR,
                    person=person,
                    now=now,
                    note=note,
                )

        async with self._turn(agent_id, ident):
            found = await requests.db.run(run)
        requests.ended(agent_id, "denied", found["inbox"])
        return found

    async def undo(
        self,
        agent_id: str,
        ident: str,
        *,
        person: Person | None,
        decided_at: str,
        target: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Undo the decision on a request (TASK-210.42). An undo of a grant
        saves a new definition version without the parts that are still
        from the grant (``undo.plan``). The version has no ``request_id``,
        so the agent gets a ``definition_changed`` wake.
        ``decided_at`` is the ``decision.at`` that the operator saw. Each
        decision writes a new ``at``, so an undo from an old card of a
        later decision fails. ``target`` is only for an automation
        (``AutomationDecisions.undo``). Raise ``RequestError`` or an
        ``AgentError``; nothing then changes."""
        requests = self._requests()
        view, now = await self._view(agent_id, ident), requests.now()
        by = OPERATOR

        def decided(conn: sqlite3.Connection) -> sqlite3.Row:
            row = find(conn, agent_id, ident)
            if row["state"] not in UNDOABLE:
                msg = f"the request {ident} is {row['state']}: no decision to undo"
                raise RequestError("conflict", msg)
            if json.loads(row["decision"]).get("at") != decided_at:
                msg = f"the decision on {ident} changed; reload the request"
                raise RequestError("conflict", msg)
            return row

        # ``decided`` checks in each transaction that the decision is still
        # the one of ``decided_at``. So its version, and the path below,
        # stay right.
        row = await requests.db.run(decided)
        if is_change(row) and row["state"] != "denied":
            agent = await self._service().get(agent_id)
            return await self._changes(row["kind"]).undo(
                agent, decided, person=person, target=target or {}
            )
        if row["kind"] == LIMITS and row["state"] != "denied":
            async with self._machine.limits_turn(agent_id):
                found = await undo_limits(
                    self._service(),
                    self._machine,
                    agent_id,
                    decided,
                    person=person,
                    now=now,
                )
            requests.ended(agent_id, "undone", found["inbox"])
            return found
        if target:
            msg = "entity_id is only for the undo of an automation"
            raise RequestError("bad_request", msg)
        if json.loads(row["decision"]).get("version") is None:
            # A denial, or an approval that changed no definition.
            def run(conn: sqlite3.Connection) -> dict[str, Any]:
                with transaction(conn):
                    found = decided(conn)
                    taken = None if found["state"] == "denied" else _NOTHING
                    return undo_row(
                        conn,
                        found,
                        by=by,
                        person=person,
                        now=now,
                        version=None,
                        taken=taken,
                    )

            found = await requests.db.run(run)
        else:
            found = await self._undo_grant(
                agent_id,
                ident,
                decided=decided,
                by=by,
                person=person,
                view=view,
                now=now,
            )
        if self._machine.ha is not None:
            self._machine.ha.invalidate(agent_id)
        requests.ended(agent_id, "undone", found["inbox"])
        return found

    async def _undo_grant(  # noqa: PLR0913 - the parts of one undo
        self,
        agent_id: str,
        ident: str,
        *,
        decided: Callable[[sqlite3.Connection], sqlite3.Row],
        by: str,
        person: Person | None,
        view: HAView,
        now: datetime,
    ) -> dict[str, Any]:
        parts: dict[str, Any] = {}

        def change(conn: sqlite3.Connection, agent: Agent) -> Amendment:
            row = decided(conn)
            decision = json.loads(row["decision"])
            number: int = decision["version"]
            history = [
                undo.Version(n, agent_store.get_version(conn, agent_id, n).definition)
                for n in range(number - 1, agent.version + 1)
            ]
            found = _kind(row).undo_plan_at(
                history,
                decision["granted"],
                _later_grants(conn, row),
                view,
                at=datetime.fromisoformat(decision["at"]),
                now=now,
            )
            parts.update(row=row, plan=found)
            return Amendment(found.definition, undo.version_note(ident, found))

        def done(conn: sqlite3.Connection, version: int | None) -> dict[str, Any]:
            found: undo.Plan = parts["plan"]
            return undo_row(
                conn,
                parts["row"],
                by=by,
                person=person,
                now=now,
                version=version,
                taken=found.to_json(),
            )

        return await self._service().amend(agent_id, change, done, person=person)

    async def for_ui(
        self, agent: Agent, requests: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """The UI form of the requests (section 18.1): ``title``, the app
        text that names the permission, ``entities`` with the names of HA,
        and for an open request ``grant``, or ``grant_problem`` when the app
        cannot approve the whole request now."""
        plain = self._requests().view()
        ha = self._machine.ha
        found = []
        for request in requests:
            if request["kind"] in CHANGE_KINDS:
                found.append(self._change_for_ui(agent, request))
                continue
            kind = KINDS[request["kind"]]
            asked = kind.load(request[kind.field])
            names = kind.entities(asked)
            grant = problem = None
            card: dict[str, Any] = {}
            view = plain
            if request["state"] == "open":
                view = await self._requests().view_of(agent.id, kind)
                card = kind.for_card(asked, view)
                try:
                    grant = self._grant(kind, asked, asked, agent, view)
                except (RequestError, DefinitionInvalidError) as err:
                    problem = _problem(err)
            found.append(
                {
                    **request,
                    "title": kind.title(asked),
                    "entities": [] if ha is None else ha.describe(names),
                    "grant": grant,
                    "grant_problem": problem,
                    **card,
                }
            )
        return found

    async def _view(self, agent_id: str, ident: str) -> HAView:
        """The view for the decision on this request."""
        requests = self._requests()
        row = await requests.db.run(lambda c: find(c, agent_id, ident))
        return await requests.view_of(agent_id, kind_of(row))

    def _change_for_ui(self, agent: Agent, request: dict[str, Any]) -> dict[str, Any]:
        """A change. The card reads the content on its own (``content``), so a
        page of the chat stays small."""
        kind, ha = CHANGE_KINDS[request["kind"]], self._machine.ha
        facts = request[kind.field]
        with contextlib.suppress(RequestError):
            # The tools can be off.
            facts = self._changes(kind.name).facts_for_ui(agent, facts)
        named = [facts["entity_id"]] if facts.get("entity_id") else []
        return {
            **request,
            kind.field: facts,
            "title": kind.title_of(facts),
            "entities": [] if ha is None else ha.describe(named),
            "grant": None,
            "grant_problem": None,
        }


def _end(now: datetime, duration: timedelta | None) -> datetime | None:
    return None if duration is None else (now + duration).replace(microsecond=0)


_NOTHING: dict[str, Any] = {"taken_back": [], "kept": []}


def _later_grants(conn: sqlite3.Connection, row: sqlite3.Row) -> list[tuple[str, Any]]:
    """The grants of the other requests of the kind that still hold and
    that can name a part of the grant of ``row``: a grant with a later
    definition version, and a grant that saved no version but saw the
    version of the grant of ``row`` or a later one. The version gives the
    order, not the time of the decision. An old row does not say what it saw
    (``seen_version``). It can be older; to keep it too is safe."""
    number = json.loads(row["decision"])["version"]
    found = []
    for other in conn.execute(
        "SELECT * FROM machine_requests WHERE agent_id = ? AND id != ?"
        " AND kind = ? AND state IN ('approved', 'partially_approved')",
        (row["agent_id"], row["id"], row["kind"]),
    ).fetchall():
        decision = json.loads(other["decision"])
        version, seen = decision.get("version"), other["seen_version"]
        granted = decision.get("granted")
        if version is not None:
            later = version > number
        else:
            later = seen is None or seen >= number
        if later and granted:
            found.append((request_id(other["id"]), granted))
    return found
