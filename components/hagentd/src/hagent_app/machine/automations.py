"""New and changed automations of machine agents (TASK-290, design-machine
section 5.17).

``Automations`` serves the channel. An agent with the right ``propose`` sends an
automation, and a person decides (``automation_decisions.py``). An agent with
the right ``change`` writes it at once. Each one is a harness request of the
kind ``automation_change``, so it has a card, and a person can undo it.

``AutomationWriter`` is the only code that writes an automation into HA. One
step is one ``move`` from a content to another one:

1. The lock: one write of the app at a time, for all agents.
2. Check that the entity that the person or the agent saw still has this ID.
3. Read the automation. If it is not the content that the step starts from,
   stop with ``conflict``. HA has no compare-and-swap, so an edit in HA between
   this read and the write (some milliseconds) can still be lost.
4. Record the pending operation in the row (``Change.started``), with its
   direction. The row has the content before, so the app can put it back.
5. Check again that the write is still permitted. Then write.

When the app does not learn the result (a lost answer, a stop), the row keeps
``started``. No other change and no other undo of this automation then starts,
for each agent and also after a restart. ``settle`` ends the operation when HA
shows its result. An old content is no proof that HA will not write any more,
so only a person can end the wait then (``AutomationDecisions.release``).

The content can hold secrets. So no log line, no audit row and no error of an
audit row holds it. The audit row has the IDs and the digests.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, NoReturn, cast

from hagent_app.agents.models import Agent
from hagent_app.common.people import Person, person_fields
from hagent_app.ha.client import HAError
from hagent_app.ha.config_api import ConfigApiError, ConfigRefusedError, HAConfigApi
from hagent_app.ha.config_check import check_automation
from hagent_app.ha.config_items import ContentError, digest, names, parse
from hagent_app.machine.automation_change import Change
from hagent_app.machine.grants import RequestError, parse_reason
from hagent_app.machine.inbox import insert_item, iso
from hagent_app.machine.messages import APP_UNPIN, Messages
from hagent_app.machine.request_kinds import CHANGE_KIND
from hagent_app.machine.requests import (
    NEW_WINDOW,
    OPERATOR,
    Requests,
    access_of,
    check_limits,
    close,
    end,
    find,
    insert_request,
    open_twin,
    parse_inbox,
    request_id,
    request_json,
    set_access,
    undo_row,
)
from hagent_app.storage.database import transaction
from hagent_app.tools.audit import MACHINE_ORIGIN, AuditCall
from hagent_app.tools.automation_tools import (
    CHANGE,
    DOMAIN,
    NOT_EDITABLE,
    PROPOSE,
    config_id,
)
from hagent_app.tools.basis import CheckedHA

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.ha import HAClient
    from hagent_app.tools.audit import AuditLog
    from hagent_app.tools.base import StateView
    from hagent_app.tools.basis import Grounds

_LOG = logging.getLogger(__name__)

# The runaway limit of the changes with no question, for each agent in 24 hours.
MAX_DIRECT: Final = 100
# How long the app waits for the entity of an automation after a write.
ENTITY_SECONDS: Final = 5.0
# The event of the inbox item after an undo.
UNDONE_EVENT: Final = "automation_change_undone"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_EDIT_FIELDS: Final = frozenset({"config", "base", "reason", "inbox"})
_ADD_FIELDS: Final = _EDIT_FIELDS - {"base"}
_UNSURE: Final = (
    "Home Assistant did not answer the write. hagent looks at the automation again "
    "and again, and records the result when it sees it. Until then, it starts no "
    "other change of this automation"
)


class UnsureError(RequestError):
    """The app does not know if HA wrote the automation."""

    def __init__(self) -> None:
        super().__init__("ha_unavailable", _UNSURE)


@dataclass(frozen=True, slots=True)
class AutomationParts:
    """The app services of the automations."""

    reader: AgentReader
    ha: HAClient
    states: StateView
    config: HAConfigApi
    grounds: Grounds
    audit: Callable[[], AuditLog | None]
    messages: Messages
    requests: Requests
    # Count one HA call of the agent. Raise ``RequestError`` at the limit.
    count: Callable[[str], None]


async def _nothing() -> None:
    return None


class AutomationWriter:
    """The writes. ``lock`` holds each one; the caller takes it."""

    def __init__(self, parts: AutomationParts) -> None:
        self.parts = parts
        self.lock = asyncio.Lock()

    async def read(self, ident: str) -> dict[str, Any] | None:
        """The automation in the file of HA. Raise ``RequestError``."""
        try:
            return await self.parts.config.get(DOMAIN, ident)
        except ConfigApiError as err:
            raise RequestError("ha_unavailable", str(err)) from None

    def target(self, ident: str) -> str | None:
        """The entity that has this ID in HA now."""
        for state in self.parts.states:
            if state.entity_id.startswith(f"{DOMAIN}.") and config_id(state) == ident:
                return state.entity_id
        return None

    def _same_target(self, ident: str, seen: str | None) -> None:
        """Raise ``conflict`` when another entity has the ID now."""
        if not self.parts.states.ready:
            raise RequestError("ha_unavailable", "the states of HA are not loaded yet")
        found = self.target(ident)
        if found == seen:
            return
        msg = (
            f"the automation {seen or ident} has no entity in Home Assistant any more"
            if found is None
            else f"the automation is now {found} in Home Assistant, not {seen}"
        )
        raise RequestError("conflict", f"{msg}. hagent wrote nothing")

    async def _wait_target(self, ident: str, seen: str | None) -> None:
        """``_same_target``. HA makes the entity again after each write, so an
        entity that is missing has some seconds to come."""
        if seen is not None:
            await self.entity_of(ident)
        self._same_target(ident, seen)

    async def move(  # noqa: PLR0913 - the parts of one step
        self,
        ident: str,
        before: Mapping[str, Any] | None,
        after: Mapping[str, Any] | None,
        *,
        seen: str | None,
        start: Callable[[], Awaitable[None]] = _nothing,
        permitted: Callable[[], Awaitable[None]] = _nothing,
    ) -> None:
        """Bring the automation from ``before`` to ``after``. ``None`` is no
        automation. ``seen`` is the entity that the person or the agent saw.
        ``start`` records the start, and ``permitted`` is the last check:
        nothing waits between it and the write. HA must have ``before``, also
        when it has ``after`` already: that is the work of somebody else. Raise
        ``RequestError``."""
        if before is not None:
            await self._wait_target(ident, seen)
        now = digest(await self.read(ident))
        if now != digest(before):
            raise _changed(now is None)
        await start()
        await permitted()
        if before is not None:
            self._same_target(ident, seen)
        config = self.parts.config
        try:
            if after is None:
                await config.delete(DOMAIN, ident)
            else:
                await config.put(DOMAIN, ident, after)
        except ConfigRefusedError as err:
            msg = f"Home Assistant refuses the automation: {err}"
            raise RequestError("bad_request", msg) from None
        except ConfigApiError as err:
            if not err.unsure:
                raise RequestError("ha_unavailable", str(err)) from None
            try:
                found = digest(await self.read(ident))
            except RequestError:
                raise UnsureError from None
            if found != digest(after):
                # HA can still be at work on it.
                raise UnsureError from None

    async def entity_of(self, ident: str) -> str | None:
        """``target``. HA makes the entity a little after a write. ``None``
        when it does not come in ``ENTITY_SECONDS``."""
        loop = asyncio.get_running_loop()
        until = loop.time() + ENTITY_SECONDS
        while True:
            found = self.target(ident)
            if found is not None or loop.time() >= until:
                return found
            await asyncio.sleep(0.1)

    @asynccontextmanager
    async def audited(
        self,
        agent: Agent,
        tool: str,
        request: Mapping[str, Any],
        origin: str | None = None,
    ) -> AsyncIterator[None]:
        """Write the audit row before the block, and its result after it. With
        no row, the block does not run. ``request`` holds no content."""
        audit = self.parts.audit()
        if audit is None:
            raise RequestError("ha_unavailable", "the tools do not run yet")
        level = "admin" if agent.definition.tools.ha.admin else DOMAIN
        call = AuditCall(
            agent.id, agent.version, None, tool, level, dict(request), origin
        )
        try:
            row = await audit.begin(call)
        except Exception:
            _LOG.exception("cannot write the audit log; the call stops")
            raise RequestError("upstream_error", "the audit log failed") from None
        fault: str | None = "the app stopped the call"
        try:
            yield
            fault = None
        except RequestError as err:
            # The message can quote the content, so the row has only the code.
            fault = err.code
            raise
        finally:
            await asyncio.shield(
                audit.finish(row, "ok" if fault is None else "error", error=fault)
            )


class ChangedError(RequestError):
    """HA has another content than the one that the step starts from."""


def _changed(gone: bool) -> RequestError:
    what = "is no longer in Home Assistant" if gone else "changed in Home Assistant"
    msg = (
        f"the automation {what} since the agent read it, so hagent wrote nothing. "
        "The agent must read it again and send a new change"
    )
    return ChangedError("conflict", msg)


class Automations:
    """New and changed automations of the channel. It holds nothing that
    approves a proposal."""

    def __init__(self, parts: AutomationParts) -> None:
        self.parts = parts
        self.writer = AutomationWriter(parts)

    async def submit(
        self,
        agent_id: str,
        entity_id: str | None,
        body: Any,
        traceparent: str | None,
    ) -> tuple[dict[str, Any], bool]:
        """``POST /automations`` (``entity_id`` is ``None``) and ``PUT
        /automations/<entity_id>``. Return the request, and True for a new one.
        Raise ``RequestError``."""
        self.parts.count(agent_id)
        agent = await self.parts.reader.get(agent_id)
        if agent is None:
            raise RequestError("not_found", "the agent does not exist")
        edit = entity_id is not None
        try:
            direct = may_send(agent, edit=edit)
        except RequestError as err:
            await self._denied(agent, entity_id, err)
            raise
        fields = _ADD_FIELDS if entity_id is None else _EDIT_FIELDS
        if not isinstance(body, Mapping):
            raise RequestError("bad_request", "the body must be a JSON object")
        if unknown := sorted(set(body) - fields):
            msg = f"the body has the unknown field {str(unknown[0])[:80]!r}"
            raise RequestError("bad_request", msg)
        reason, inbox = parse_reason(body.get("reason")), parse_inbox(body.get("inbox"))
        base = body.get("base")
        # A wrong base can be private text, so it does not go into the audit.
        # A package has no digest, and its own error below.
        known = base if isinstance(base, str) and _DIGEST.fullmatch(base) else None
        ident = uuid.uuid4().hex if entity_id is None else self._id_of(entity_id)
        try:
            new = await asyncio.to_thread(
                parse, body.get("config"), None if entity_id is None else ident
            )
        except ContentError as err:
            raise RequestError("bad_request", str(err)) from None
        facts = {
            "entity_id": entity_id,
            "automation_id": ident,
            "base": known,
            "digest": digest(new),
        }

        async def permitted() -> None:
            await self._permitted(agent, edit=edit, direct=direct)

        tool = CHANGE if direct else PROPOSE
        async with self.writer.audited(agent, tool, facts, MACHINE_ORIGIN):
            old = None
            if entity_id is not None:
                await permitted()
                old = await self.writer.read(ident)
                if old is None:
                    raise RequestError("not_editable", NOT_EDITABLE)
                if known is None:
                    msg = "base must be the digest of the automation that you read"
                    raise RequestError("bad_request", msg)
                if digest(old) != known:
                    raise _changed(gone=False)
                if digest(old) == digest(new):
                    raise RequestError("conflict", "the change changes nothing")
            expansion = await self._check(new, permitted)
            change = Change(
                ident, entity_id, old, new, direct=direct, expansion=expansion
            )
            save = self._write if direct else self._propose
            return await save(agent, change, reason, inbox, traceparent)

    def _id_of(self, entity_id: str) -> str:
        states = self.parts.states
        if not states.ready:
            raise RequestError("ha_unavailable", "the states of HA are not loaded yet")
        state = states.get(entity_id)
        if state is None or not entity_id.startswith(f"{DOMAIN}."):
            msg = f"Home Assistant has no automation {entity_id[:255]!r}"
            raise RequestError("not_found", msg)
        ident = config_id(state)
        if ident is None:
            raise RequestError("not_editable", NOT_EDITABLE)
        return ident

    async def _check(
        self, new: Mapping[str, Any], permitted: Callable[[], Awaitable[None]]
    ) -> Mapping[str, Any] | None:
        """Check the content with HA. Return what a filled blueprint names, or
        ``None`` with no blueprint. ``permitted`` runs before each command."""
        ha = cast("HAClient", CheckedHA(self.parts.ha, permitted))
        try:
            filled = await check_automation(ha, new)
        except ContentError as err:
            raise RequestError("bad_request", str(err)) from None
        except (HAError, TimeoutError) as err:
            msg = f"Home Assistant did not check the automation ({type(err).__name__})"
            raise RequestError("ha_unavailable", msg) from None
        if filled is new:
            return None
        known = frozenset(s.entity_id for s in self.parts.states)
        return await asyncio.to_thread(names, filled, known.__contains__)

    async def _denied(
        self, agent: Agent, entity_id: str | None, err: RequestError
    ) -> None:
        audit = self.parts.audit()
        if audit is None:
            return
        level = "admin" if agent.definition.tools.ha.admin else DOMAIN
        request = {"entity_id": entity_id}
        call = AuditCall(
            agent.id, agent.version, None, PROPOSE, level, request, MACHINE_ORIGIN
        )
        try:
            await audit.denied(call, err.code, err.message)
        except Exception:
            _LOG.exception("cannot record a denied call")

    # --------------------------------------------------------- the proposal

    async def _propose(
        self,
        agent: Agent,
        change: Change,
        reason: str,
        inbox: str,
        traceparent: str | None,
    ) -> tuple[dict[str, Any], bool]:
        requests, messages = self.parts.requests, self.parts.messages
        now = requests.now()

        def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], str | None]:
            with transaction(conn):
                self._still(conn, agent.id, change)
                check_free(conn, change.automation_id)
                same = open_twin(conn, agent.id, iso(now), CHANGE_KIND, change)
                if same is not None:
                    return request_json(same), None
                check_limits(conn, agent.id, now)
                row, pin_id = insert_request(
                    conn,
                    messages,
                    agent.id,
                    CHANGE_KIND,
                    change,
                    reason=reason,
                    inbox=inbox,
                    text=CHANGE_KIND.card_text,
                    traceparent=traceparent,
                    now=now,
                )
                return request_json(row), pin_id

        found, pin_id = await requests.db.run(run)
        if pin_id is None:
            return found, False
        await messages.card_posted(
            agent.id, found["message_id"], pin_id, CHANGE_KIND.notice_title(change)
        )
        return found, True

    def _still(self, conn: sqlite3.Connection, agent_id: str, change: Change) -> None:
        """The agent still has the right, in the transaction of the row."""
        now = self.parts.reader.find(conn, agent_id)
        if now is None:
            raise RequestError("not_found", "the agent does not exist")
        if may_send(now, edit=not change.adds) is not change.direct:
            msg = "the rights of the agent changed during the call; try again"
            raise RequestError("conflict", msg)

    # ---------------------------------------------------- the direct change

    async def _write(
        self,
        agent: Agent,
        change: Change,
        reason: str,
        inbox: str,
        traceparent: str | None,
    ) -> tuple[dict[str, Any], bool]:
        requests, messages = self.parts.requests, self.parts.messages
        row: sqlite3.Row | None = None

        def begin(conn: sqlite3.Connection) -> sqlite3.Row:
            with transaction(conn):
                now = requests.now()
                self._still(conn, agent.id, change)
                check_free(conn, change.automation_id)
                _direct_limit(conn, agent.id, now)
                started = started_by(None, APP_UNPIN, None, now)
                row, _ = insert_request(
                    conn,
                    messages,
                    agent.id,
                    CHANGE_KIND,
                    change.with_started(started),
                    reason=reason,
                    inbox=inbox,
                    text=CHANGE_KIND.direct_text,
                    traceparent=traceparent,
                    now=now,
                )
                return row

        async def start() -> None:
            """The base is right now, so the row and its operation begin."""
            nonlocal row
            row = await requests.db.run(begin)

        async def permitted() -> None:
            await self._permitted(agent, edit=not change.adds, direct=True)

        async with self.writer.lock:
            try:
                await self.writer.move(
                    change.automation_id,
                    change.base,
                    change.new,
                    seen=change.entity_id,
                    start=start,
                    permitted=permitted,
                )
            except UnsureError:
                messages.card_changed(agent.id, "request_posted")
                raise
            except RequestError:
                if row is not None:
                    await self.give_up(row)
                raise
            assert row is not None  # noqa: S101 - move ran start
            found = await self.done(row, access_of(row), item=False)
        return found, True

    async def _permitted(self, agent: Agent, *, edit: bool, direct: bool) -> None:
        """The right to send the change as it is now. The database has the
        newest definition. An event can name a later one that came during the
        read, so look again then. It returns with no wait after the last look."""
        newest = self.parts.grounds.definitions
        current = await self.parts.reader.get(agent.id)
        while current is not None and not newest.newest(current.id, current.version):
            current = await self.parts.reader.get(agent.id)
        if current is None or (not may_send(current, edit=edit) and direct):
            msg = "the agent lost the right to change automations during the call"
            raise RequestError("scope_denied", msg)

    async def give_up(self, row: sqlite3.Row) -> None:
        """Close a direct change that wrote nothing."""
        requests, agent_id = self.parts.requests, row["agent_id"]
        stamp = iso(requests.now())

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                end_operation(conn, row, access_of(row))
                close(conn, row, "withdrawn", APP_UNPIN, stamp, None)

        await requests.db.run(run)
        self.parts.messages.card_changed(agent_id, "request_withdrawn")

    async def done(
        self, row: sqlite3.Row, change: Change, *, item: bool
    ) -> dict[str, Any]:
        """Record that HA has the new content. ``change.started`` tells who
        decided."""
        requests, agent_id = self.parts.requests, row["agent_id"]
        entity_id = change.entity_id
        if entity_id is None:
            entity_id = await self.writer.entity_of(change.automation_id)
        started = change.started or {}

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                return end(
                    conn,
                    end_operation(conn, row, change, entity_id),
                    "approved",
                    by=started.get("by", APP_UNPIN),
                    person=_person(started),
                    now=requests.now(),
                    note=started.get("note"),
                    extra={
                        "entity_id": entity_id,
                        "automation_id": change.automation_id,
                    },
                    item=item,
                )

        found = await requests.db.run(run)
        requests.ended(agent_id, "approved", found["inbox"])
        return found

    async def undone(self, row: sqlite3.Row, change: Change) -> dict[str, Any]:
        """Record that HA has the content before the change again, and tell the
        agent, in one transaction. ``change.started`` tells who undid it."""
        requests, agent_id = self.parts.requests, row["agent_id"]
        started = change.started or {}
        ident = request_id(row["id"])
        if change.adds:
            taken = f"the new automation {change.entity_id or ''}".strip()
        else:
            taken = f"the change of {change.entity_id}"

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            now = requests.now()
            with transaction(conn):
                found = undo_row(
                    conn,
                    end_operation(conn, row, change),
                    by=started.get("by", OPERATOR),
                    person=_person(started),
                    now=now,
                    version=None,
                    taken={"taken_back": [taken], "kept": []},
                    again=False,
                )
                insert_item(
                    conn,
                    agent_id,
                    "wake",
                    "app",
                    "A person undid your change of an automation",
                    {
                        "event": UNDONE_EVENT,
                        "request_id": ident,
                        "action": "add" if change.adds else "edit",
                        "entity_id": change.entity_id,
                        "automation_id": change.automation_id,
                    },
                    now=now,
                    over_limit=True,
                    inbox=row["inbox"],
                )
                return found

        found = await requests.db.run(run)
        requests.ended(agent_id, "undone", row["inbox"])
        return found

    # ----------------------------------------------------- the lost results

    async def settle(self) -> int:
        """Record the result of each pending operation that HA shows now.
        Return how many it recorded."""
        requests = self.parts.requests
        rows = await requests.db.run(
            lambda c: c.execute(
                "SELECT agent_id, id FROM machine_requests WHERE kind = ?"
                " AND json_extract(access, '$.started') IS NOT NULL",
                (CHANGE_KIND.name,),
            ).fetchall()
        )
        count = 0
        for found in rows:
            async with self.writer.lock:
                count += await self._settle(found["agent_id"], request_id(found["id"]))
        return count

    async def _settle(self, agent_id: str, ident: str) -> bool:
        requests = self.parts.requests
        try:
            # Read the row again: the lock can have been with its write.
            row = await requests.db.run(lambda c: find(c, agent_id, ident))
            found = await self.recorded(row)
        except RequestError:
            # The row is gone, or HA does not answer.
            return False
        if found is None:
            return False
        _LOG.info("recorded the result of an automation write (%s)", ident)
        return True

    async def recorded(self, row: sqlite3.Row) -> dict[str, Any] | None:
        """End the pending operation of ``row`` if HA shows its result, and
        return the request. Return ``None`` if there is no operation, or if HA
        has another content: HA can then still be at work. The caller holds the
        lock. Raise ``RequestError``."""
        change: Change = access_of(row)
        if change.started is None:
            return None
        current = digest(await self.writer.read(change.automation_id))
        if current != digest(change.result):
            return None
        if change.undoing:
            return await self.undone(row, change)
        return await self.done(row, change, item=True)


def started_by(
    person: Person | None,
    by: str,
    note: str | None,
    now: datetime,
    *,
    undo: bool = False,
) -> dict[str, Any]:
    """``Change.started``: the pending operation with an ID of its own, and who
    decided it."""
    who = person_fields(person)
    ident = uuid.uuid4().hex
    return {"id": ident, "undo": undo, "at": iso(now), "by": by, "note": note, **who}


def end_operation(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    change: Change,
    entity_id: str | None = None,
) -> sqlite3.Row:
    """End the pending operation of ``change``, in the transaction of the
    caller. Return the row of now. Raise ``conflict`` when the row has another
    operation: a late result closes only its own one."""
    agent_id, ident = row["agent_id"], request_id(row["id"])
    current: Change = access_of(find(conn, agent_id, ident))
    if change.operation is None or current.operation != change.operation:
        msg = f"the request {ident} does not wait for this answer any more"
        raise RequestError("conflict", msg)
    set_access(conn, row, change.with_started(None).with_entity(entity_id))
    return find(conn, agent_id, ident)


def _person(started: Mapping[str, Any]) -> Person | None:
    if not started.get("user_id"):
        return None
    return Person(started["user_id"], started.get("user_name") or "")


def check_free(conn: sqlite3.Connection, automation_id: str) -> None:
    """Raise ``conflict`` when this automation has a pending operation, of each
    agent. The caller starts its own one in the same transaction."""
    row = conn.execute(
        "SELECT id FROM machine_requests WHERE kind = ?"
        " AND json_extract(access, '$.automation_id') = ?"
        " AND json_extract(access, '$.started') IS NOT NULL",
        (CHANGE_KIND.name, automation_id),
    ).fetchone()
    if row is not None:
        msg = (
            "hagent waits for the answer of Home Assistant about another change of "
            f"this automation ({request_id(row['id'])}). Try again later. A person "
            "can end the wait on the card of that change"
        )
        raise RequestError("conflict", msg)


def _refuse(message: str) -> NoReturn:
    raise RequestError("scope_denied", message)


def may_send(agent: Agent, *, edit: bool) -> bool:
    """True for a direct change, False for a proposal. Raise
    ``scope_denied``."""
    rights = agent.definition.tools.ha.automation_rights
    if not (rights.change or rights.propose):
        _refuse(
            "the agent does not have the right to propose automations; ask for it "
            "with a request of the kind automations"
        )
    if edit and not rights.view:
        _refuse("a change of an automation also needs the right to view it")
    return rights.change


def _direct_limit(conn: sqlite3.Connection, agent_id: str, now: datetime) -> None:
    count = conn.execute(
        "SELECT COUNT(*) FROM machine_requests WHERE agent_id = ? AND kind = ?"
        " AND created_at > ? AND json_extract(access, '$.direct') = 1",
        (agent_id, CHANGE_KIND.name, iso(now - NEW_WINDOW)),
    ).fetchone()[0]
    if count >= MAX_DIRECT:
        msg = f"the agent changed {MAX_DIRECT} automations in 24 hours, the limit"
        raise RequestError("rate_limited", msg)
