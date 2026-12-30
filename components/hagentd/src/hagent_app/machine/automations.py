"""New and changed automations of machine agents (TASK-290, design-machine
section 5.16).

``Automations`` serves the channel. An agent with the right ``propose`` sends an
automation, and a person decides (``automation_decisions.py``). An agent with
the right ``change`` writes it at once. Each one is a harness request of the
kind ``automation_change``, so it has a card, and a person can undo it.

``AutomationWriter`` is the only code that writes an automation into HA. One
step is one ``move`` from a content to another one:

1. The lock: one write of the app at a time, for all agents.
2. Read the automation. If it is not the content that the change started from,
   stop with ``conflict``. So the app never overwrites an edit that it did not
   see. HA has no compare-and-swap, so an edit in HA between this read and the
   write (some milliseconds) can still be lost.
3. Record in the row that the write starts. The row has the content before, so
   the app can always put it back.
4. Check again that the write is still permitted. Then write.

When the app does not learn the result (a lost answer, a stop), the row keeps
``started``. ``settle`` reads HA later and records what happened.

The content can hold secrets. So no log line, no audit row and no error of an
audit row holds it. The audit row has the IDs and the digests.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, NoReturn

from hagent_app.agents.models import Agent
from hagent_app.common.people import Person, person_fields
from hagent_app.ha.client import HAError
from hagent_app.ha.config_api import ConfigApiError, ConfigRefusedError, HAConfigApi
from hagent_app.ha.config_check import check_automation
from hagent_app.ha.config_items import ContentError, digest, parse
from hagent_app.machine.automation_change import Change
from hagent_app.machine.grants import RequestError, parse_reason
from hagent_app.machine.inbox import iso
from hagent_app.machine.messages import APP_UNPIN, Messages
from hagent_app.machine.request_kinds import CHANGE_KIND
from hagent_app.machine.requests import (
    NEW_WINDOW,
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

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.ha import HAClient
    from hagent_app.tools.audit import AuditLog
    from hagent_app.tools.base import StateView
    from hagent_app.tools.basis import Grounds

_LOG = logging.getLogger(__name__)

# The runaway limit of the changes with no question, for each agent in 24 hours.
MAX_DIRECT: Final = 100
# How long the app waits for the entity of a new automation.
ENTITY_SECONDS: Final = 5.0
# A write that is older than this has ended in HA, so ``settle`` can read it.
SETTLE_AFTER: Final = timedelta(seconds=60)
_EDIT_FIELDS: Final = frozenset({"config", "base", "reason", "inbox"})
_ADD_FIELDS: Final = _EDIT_FIELDS - {"base"}
_UNSURE: Final = (
    "Home Assistant did not answer the write. hagent looks at the automation again "
    "in about a minute and records the result"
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

    async def move(
        self,
        ident: str,
        before: Mapping[str, Any] | None,
        after: Mapping[str, Any] | None,
        *,
        start: Callable[[], Awaitable[None]] = _nothing,
        permitted: Callable[[], Awaitable[None]] = _nothing,
    ) -> bool:
        """Bring the automation from ``before`` to ``after``. ``None`` is no
        automation. Return False when HA has ``after`` already. ``start``
        records the start, and ``permitted`` is the last check: nothing waits
        between it and the write. Raise ``RequestError``."""
        now = digest(await self.read(ident))
        if now == digest(after):
            return False
        if now != digest(before):
            raise _changed(now is None)
        await start()
        await permitted()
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
        return True

    async def entity_of(self, ident: str) -> str | None:
        """The entity of a new automation. HA makes it a little after the
        write. ``None`` when it does not come in ``ENTITY_SECONDS``."""
        states = self.parts.states
        loop = asyncio.get_running_loop()
        until = loop.time() + ENTITY_SECONDS
        while True:
            for state in states:
                if state.entity_id.startswith(f"{DOMAIN}.") and (
                    config_id(state) == ident
                ):
                    return state.entity_id
            if loop.time() >= until:
                return None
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


def _changed(gone: bool) -> RequestError:
    what = "is no longer in Home Assistant" if gone else "changed in Home Assistant"
    msg = (
        f"the automation {what} since the agent read it, so hagent wrote nothing. "
        "The agent must read it again and send a new change"
    )
    return RequestError("conflict", msg)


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
        try:
            direct = _may(agent, edit=entity_id is not None)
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
        if entity_id is not None and not isinstance(base, str):
            msg = "base must be the digest of the automation that you read"
            raise RequestError("bad_request", msg)
        ident = uuid.uuid4().hex if entity_id is None else self._id_of(entity_id)
        try:
            new = parse(body.get("config"), None if entity_id is None else ident)
        except ContentError as err:
            raise RequestError("bad_request", str(err)) from None
        facts = {
            "entity_id": entity_id,
            "automation_id": ident,
            "base": base,
            "digest": digest(new),
        }
        tool = CHANGE if direct else PROPOSE
        async with self.writer.audited(agent, tool, facts, MACHINE_ORIGIN):
            old = None
            if entity_id is not None:
                old = await self.writer.read(ident)
                if old is None:
                    raise RequestError("not_editable", NOT_EDITABLE)
                if digest(old) != base:
                    raise _changed(gone=False)
                if digest(old) == digest(new):
                    raise RequestError("conflict", "the change changes nothing")
            await self._check(new)
            change = Change(ident, entity_id, old, new, direct=direct)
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

    async def _check(self, new: Mapping[str, Any]) -> None:
        try:
            await check_automation(self.parts.ha, new)
        except ContentError as err:
            raise RequestError("bad_request", str(err)) from None
        except (HAError, TimeoutError) as err:
            msg = f"Home Assistant did not check the automation ({type(err).__name__})"
            raise RequestError("ha_unavailable", msg) from None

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
        if _may(now, edit=not change.adds) is not change.direct:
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
        now = requests.now()
        change = change.with_started({"at": iso(now), "by": APP_UNPIN})

        def begin(conn: sqlite3.Connection) -> sqlite3.Row:
            with transaction(conn):
                self._still(conn, agent.id, change)
                _direct_limit(conn, agent.id, now)
                row, _ = insert_request(
                    conn,
                    messages,
                    agent.id,
                    CHANGE_KIND,
                    change,
                    reason=reason,
                    inbox=inbox,
                    text=CHANGE_KIND.direct_text,
                    traceparent=traceparent,
                    now=now,
                )
                return row

        async def permitted() -> None:
            await self._permitted(agent, change)

        async with self.writer.lock:
            row = await requests.db.run(begin)
            try:
                await self.writer.move(
                    change.automation_id, change.base, change.new, permitted=permitted
                )
            except UnsureError:
                messages.card_changed(agent.id, "request_posted")
                raise
            except RequestError:
                await self._give_up(row)
                raise
            found = await self.done(row, change, item=False)
        return found, True

    async def _permitted(self, agent: Agent, change: Change) -> None:
        """The right ``change`` as it is now. The database has the newest
        definition. An event can name a later one that came during the read, so
        look again then. It returns with no wait after the last look."""
        newest = self.parts.grounds.definitions
        current = await self.parts.reader.get(agent.id)
        while current is not None and not newest.newest(current.id, current.version):
            current = await self.parts.reader.get(agent.id)
        if current is None or _may(current, edit=not change.adds) is not True:
            msg = "the agent lost the right to change automations during the call"
            raise RequestError("scope_denied", msg)

    async def _give_up(self, row: sqlite3.Row) -> None:
        """Close a direct change that wrote nothing."""
        requests, agent_id = self.parts.requests, row["agent_id"]
        stamp = iso(requests.now())

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                set_access(conn, row, access_of(row).with_started(None))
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
        final = change.with_started(None).with_entity(entity_id)
        person = None
        if started.get("user_id"):
            person = Person(started["user_id"], started.get("user_name") or "")

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                set_access(conn, row, final)
                return end(
                    conn,
                    find(conn, agent_id, request_id(row["id"])),
                    "approved",
                    by=started.get("by", APP_UNPIN),
                    person=person,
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

    # ----------------------------------------------------- the lost results

    async def settle(self) -> int:
        """Record the result of each write whose answer the app did not get.
        Return how many it recorded."""
        requests = self.parts.requests
        rows = await requests.db.run(
            lambda c: c.execute(
                "SELECT agent_id, id FROM machine_requests WHERE state = 'open'"
                " AND kind = ? AND json_extract(access, '$.started') IS NOT NULL",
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
        # Read the row again: the lock can have been with its write.
        row = await requests.db.run(lambda c: find(c, agent_id, ident))
        change: Change = access_of(row)
        if row["state"] != "open" or change.started is None:
            return False
        at = datetime.fromisoformat(change.started["at"])
        if requests.now() - at < SETTLE_AFTER:
            return False
        try:
            current = digest(await self.writer.read(change.automation_id))
        except RequestError:
            return False
        if current == digest(change.new):
            await self.done(row, change, item=True)
        elif change.direct:
            await self._give_up(row)
        else:
            # HA has another content. The request is open again: an approval
            # compares the content, as each approval does.
            await requests.db.run(
                lambda c: set_access(c, row, change.with_started(None))
            )
            self.parts.messages.card_changed(agent_id, "request_posted")
        _LOG.info("recorded the result of an automation write (%s)", ident)
        return True


def started_by(person: Person | None, by: str, note: str | None, now: datetime) -> Any:
    """``Change.started`` for a decision of a person."""
    return {"at": iso(now), "by": by, "note": note, **person_fields(person)}


def _refuse(message: str) -> NoReturn:
    raise RequestError("scope_denied", message)


def _may(agent: Agent, *, edit: bool) -> bool:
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
