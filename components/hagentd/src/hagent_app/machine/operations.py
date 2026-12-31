"""The pending operation of a change that a person approves (TASK-290,
TASK-300).

A **change** is a request whose approval writes something into HA. Its access
has the field ``started`` while the app writes or undoes it and does not know
the result: the **pending operation**. It holds an ID of its own, who decided,
and the direction (``undo``). It stays over a restart of the app.

``audited`` writes the audit row of a step. The row never holds content.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol, Self

from hagent_app.common.people import Person, person_fields
from hagent_app.machine.grants import RequestError
from hagent_app.machine.inbox import iso
from hagent_app.machine.requests import access_of, find, request_id, set_access
from hagent_app.storage.database import transaction
from hagent_app.tools.audit import AuditCall

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.tools.audit import AuditLog

_LOG = logging.getLogger(__name__)


class Startable(Protocol):
    """The access of a change."""

    @property
    def operation(self) -> str | None: ...

    def with_started(self, started: Mapping[str, Any] | None) -> Self: ...


def started_by(
    person: Person | None,
    by: str,
    note: str | None,
    now: datetime,
    *,
    undo: bool = False,
) -> dict[str, Any]:
    """The pending operation with an ID of its own, and who decided it."""
    who = person_fields(person)
    ident = uuid.uuid4().hex
    return {"id": ident, "undo": undo, "at": iso(now), "by": by, "note": note, **who}


def person_who(started: Mapping[str, Any]) -> Person | None:
    """The person of a pending operation."""
    if not started.get("user_id"):
        return None
    return Person(started["user_id"], started.get("user_name") or "")


def end_operation(
    conn: sqlite3.Connection, row: sqlite3.Row, change: Startable
) -> sqlite3.Row:
    """End the pending operation of ``change`` and store ``change``, in the
    transaction of the caller. Return the row of now. Raise ``conflict`` when
    the row has another operation: a late result closes only its own one."""
    agent_id, ident = row["agent_id"], request_id(row["id"])
    current: Startable = access_of(find(conn, agent_id, ident))
    if change.operation is None or current.operation != change.operation:
        msg = f"the request {ident} does not wait for this answer any more"
        raise RequestError("conflict", msg)
    set_access(conn, row, change.with_started(None))
    return find(conn, agent_id, ident)


def stop_operation(
    conn: sqlite3.Connection, row: sqlite3.Row, change: Startable
) -> None:
    """End the operation with no result: the request is as before it."""
    with transaction(conn):
        end_operation(conn, row, change)


@asynccontextmanager
async def audited(  # noqa: PLR0913, PLR0917 - the parts of one audit row
    log: Callable[[], AuditLog | None],
    agent: Agent,
    tool: str,
    level: str,
    request: Mapping[str, Any],
    origin: str | None = None,
) -> AsyncIterator[None]:
    """Write the audit row before the block, and its result after it. With
    no row, the block does not run. ``request`` holds no content."""
    audit = log()
    if audit is None:
        raise RequestError("ha_unavailable", "the tools do not run yet")
    call = AuditCall(agent.id, agent.version, None, tool, level, dict(request), origin)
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


async def denied(  # noqa: PLR0913, PLR0917 - the parts of one audit row
    log: Callable[[], AuditLog | None],
    agent: Agent,
    tool: str,
    level: str,
    request: Mapping[str, Any],
    origin: str,
    err: RequestError,
) -> None:
    """Record a call that the scope refused."""
    audit = log()
    if audit is None:
        return
    call = AuditCall(agent.id, agent.version, None, tool, level, dict(request), origin)
    try:
        await audit.denied(call, err.code, err.message)
    except Exception:
        _LOG.exception("cannot record a denied call")
