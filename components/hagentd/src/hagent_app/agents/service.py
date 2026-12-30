"""Agent definitions: the read interface and the write service.

``AgentReader`` only reads. Give it to every part of the runtime that needs
agent definitions, for example the tool executor (task-8) and the router.
It has no write method, and its results are frozen.

``AgentService`` reads and writes. The management API uses it, and the
``manage`` change tools use it through ``ManageWriterComponent``
(task-31.2, design section 8). No other agent tool reaches it. Each
write publishes a change event on the ``agents`` topic.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from hagent_app.agents import store
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import (
    Agent,
    AgentVersion,
    Amendment,
    DefinitionInvalidError,
    FieldChange,
    ResetKeep,
    StoredAgent,
    UnsupportedAgent,
    VersionRecord,
)
from hagent_app.common.people import Person
from hagent_app.harness.kinds import UNKNOWN_AGENT_KIND
from hagent_app.http.events import ChangeEvents
from hagent_app.storage import Database, transaction

if TYPE_CHECKING:
    import sqlite3

TOPIC = "agents"

# Checks a definition against data outside it, for example the cache
# lifetime table. Returns errors in the API format (``loc``, ``msg``,
# ``type``), or an empty list.
type DefinitionCheck = Callable[[AgentDefinition], list[dict[str, Any]]]
_LOG = logging.getLogger(__name__)


class AgentReader:
    """Read-only access to agents and their definition versions."""

    __slots__ = ("_db",)

    def __init__(self, db: Database) -> None:
        self._db = db

    async def list_agents(self) -> list[Agent]:
        """Every live agent, sorted by name."""
        return await self._db.run(store.list_agents)

    async def get(self, agent_id: str) -> Agent | None:
        """The live agent and its current version, or ``None``. ``None`` also for
        an agent that the app cannot run: ``exists`` tells the difference."""
        return await self._db.run(lambda c: store.find_agent(c, agent_id))

    async def exists(self, agent_id: str) -> bool:
        """True for a live agent, also one that the app cannot run. Ask before
        you remove what belongs to an agent."""
        return await self._db.run(lambda c: store.stored_agent(c, agent_id)) is not None

    async def enabled(self, agent_id: str) -> bool:
        """The agent is live and on. It reads no definition."""
        return await self._db.run(lambda c: store.enabled(c, agent_id))

    @staticmethod
    def find(conn: sqlite3.Connection, agent_id: str) -> Agent | None:
        """``get`` in the transaction of the caller. Use it when a write
        depends on the current definition."""
        return store.find_agent(conn, agent_id)

    async def get_version(self, agent_id: str, version: int) -> AgentVersion | None:
        """One definition version that loads, also of a deleted agent, or ``None``.

        History records name a version. Use this to read it.
        """
        return await self._db.run(lambda c: store.find_version(c, agent_id, version))

    async def versions(self, agent_id: str) -> list[VersionRecord]:
        """Every version of a live agent, newest first.

        Raise ``AgentNotFoundError``.
        """
        return await self._db.run(lambda c: store.list_versions(c, agent_id))

    async def version(self, agent_id: str, version: int) -> AgentVersion:
        """One version of a live agent. Raise an ``AgentError``."""
        return await self._db.run(lambda c: store.get_version(c, agent_id, version))

    async def diff(self, agent_id: str, old: int, new: int) -> list[FieldChange]:
        """The fields that differ between two versions of a live agent."""
        a = await self.version(agent_id, old)
        b = await self.version(agent_id, new)
        return store.diff_definitions(a.definition, b.definition)

    async def ancestors(self, agent_id: str) -> list[Agent]:
        """The live ancestors of a sub-agent, the parent first (task-51.5).

        Empty for an agent with no parent. Raise ``AgentNotFoundError`` when
        an ancestor is deleted.
        """
        return await self._db.run(lambda c: store.ancestors(c, agent_id))

    async def sub_agents(self, parent_id: str) -> list[Agent]:
        """The live sub-agents of an agent, sorted by name."""
        return await self._db.run(lambda c: store.sub_agents(c, parent_id))


class AgentSwitch:
    """Turn agents on or off, and nothing else.

    The integration link uses it for the switch entity of each agent. It
    cannot change a definition. The link component holds this object, not
    ``AgentService``, so the router listeners of the link lead to no
    definition writer (task-31.2 review N1).
    """

    __slots__ = ("_db", "_events")

    def __init__(self, db: Database, events: ChangeEvents) -> None:
        self._db = db
        self._events = events

    async def set_enabled(
        self,
        agent_id: str,
        enabled: bool,
        *,
        base_version: int | None = None,
        expect_enabled: bool | None = None,
    ) -> Agent:
        """Turn an agent on or off. The base checks run in the write."""
        agent = await self._db.run(
            lambda c: store.set_enabled(
                c,
                agent_id,
                enabled,
                base_version=base_version,
                expect_enabled=expect_enabled,
            )
        )
        self._events.publish(
            TOPIC,
            "updated",
            agent.id,
            {"version": agent.version, "enabled": agent.enabled},
        )
        return agent


class AgentKinds:
    """The kind of each agent in memory (TASK-208.4), for the sync readers
    of the harness settings (the providers). The kind of an agent is fixed
    when the agent is made. ``load`` reads every agent, and the service
    adds each new agent. An unknown agent reads as ``UNKNOWN_AGENT_KIND``."""

    def __init__(self) -> None:
        self._kinds: dict[str, str] = {}

    async def load(self, db: Database) -> None:
        """Read the kind of every agent."""
        self._kinds = await db.run(store.agent_kinds)

    def note(self, agent: Agent) -> None:
        """Keep the kind of ``agent``."""
        self._kinds[agent.id] = agent.definition.kind

    def __call__(self, agent_id: str) -> str:
        """The kind of ``agent_id``."""
        return self._kinds.get(agent_id, UNKNOWN_AGENT_KIND)


class AgentService:
    """Create, change and delete agents. For the management API only.

    ``person`` of a write is the person of the session. The new version records
    it (TASK-267.2).
    """

    def __init__(
        self,
        db: Database,
        events: ChangeEvents,
        check: DefinitionCheck | None = None,
        *,
        kinds: AgentKinds | None = None,
    ) -> None:
        self._db = db
        self._events = events
        self._kinds = kinds
        self._check = check
        self.reader = AgentReader(db)

    def check(self, definition: AgentDefinition) -> None:
        """Run the outside check. Raise ``DefinitionInvalidError``."""
        errors = self._check(definition) if self._check is not None else []
        if errors:
            msg = "the agent definition is not valid"
            raise DefinitionInvalidError(msg, errors)

    def _publish(self, action: str, agent: Agent) -> None:
        if action == "created" and self._kinds is not None:
            self._kinds.note(agent)
        self._events.publish(
            TOPIC,
            action,
            agent.id,
            {"version": agent.version, "enabled": agent.enabled},
        )

    async def list_agents(self) -> list[Agent]:
        """Every live agent."""
        return await self._db.run(store.list_agents)

    async def unsupported_agents(self) -> list[UnsupportedAgent]:
        """The live agents that the app cannot run, with the reason of each."""
        return await self._db.run(store.unsupported_agents)

    async def stored(self, agent_id: str) -> StoredAgent:
        """The row of one live agent with its definition as it is stored, also
        when the app cannot run it. Raise ``AgentNotFoundError``."""
        return await self._db.run(lambda c: store.get_stored(c, agent_id))

    async def get(self, agent_id: str) -> Agent:
        """One live agent. Raise ``AgentNotFoundError``."""
        return await self._db.run(lambda c: store.get_agent(c, agent_id))

    async def create(
        self,
        definition: AgentDefinition,
        *,
        parent_agent_id: str | None = None,
        person: Person | None = None,
        also: Callable[[sqlite3.Connection, str], None] | None = None,
        adopt: str | None = None,
    ) -> Agent:
        """Create an agent.

        ``parent_agent_id`` creates a sub-agent of that agent (task-51.5).
        ``also`` writes the rows of the caller in the same transaction, and
        ``adopt`` is the ID of the agent of a found machine
        (``store.create_agent``).
        """
        self.check(definition)
        agent = await self._db.run(
            lambda c: store.create_agent(
                c,
                definition,
                parent_agent_id=parent_agent_id,
                person=person,
                also=also,
                adopt=adopt,
            )
        )
        self._publish("created", agent)
        return agent

    async def update(
        self,
        agent_id: str,
        definition: AgentDefinition,
        base_version: int | None = None,
        *,
        person: Person | None = None,
    ) -> Agent:
        """Save a changed definition as a new version."""
        self.check(definition)
        agent, changed = await self._db.run(
            lambda c: store.update_agent(
                c, agent_id, definition, base_version=base_version, person=person
            )
        )
        if changed:
            self._publish("updated", agent)
        return agent

    async def amend[R](
        self,
        agent_id: str,
        change: Callable[[sqlite3.Connection, Agent], Amendment],
        done: Callable[[sqlite3.Connection, int | None], R],
        *,
        person: Person | None = None,
        base_version: int | None = None,
    ) -> R:
        """Change the current definition in one transaction with the records
        of the caller (the approval of a harness request, TASK-210.17).

        ``change`` gets the current agent and returns the definition to
        save. ``done`` gets the number of the new version, or ``None`` when
        the definition was equal, and writes the records of the caller. A
        failure of either one, or of the normal checks of a save, changes
        nothing. Return the result of ``done``."""

        def run(conn: sqlite3.Connection) -> tuple[Agent, bool, R]:
            with transaction(conn):
                new = change(conn, store.get_agent(conn, agent_id))
                self.check(new.definition)
                changed = store.save_version(
                    conn,
                    agent_id,
                    new.definition,
                    base_version=base_version,
                    note=new.note,
                    request_id=new.request_id,
                    person=person,
                )
                agent = store.get_agent(conn, agent_id)
                return agent, changed, done(conn, agent.version if changed else None)

        agent, changed, result = await self._db.run(run)
        if changed:
            self._publish("updated", agent)
        return result

    async def copy(
        self,
        agent_id: str,
        name: str | None = None,
        base_version: int | None = None,
        *,
        person: Person | None = None,
        also: Callable[[sqlite3.Connection, str], None] | None = None,
    ) -> Agent:
        """Copy an agent. ``also`` is the one of ``create``."""
        agent = await self._db.run(
            lambda c: store.copy_agent(
                c,
                agent_id,
                name,
                base_version=base_version,
                person=person,
                also=also,
            )
        )
        self._publish("created", agent)
        return agent

    async def set_enabled(
        self,
        agent_id: str,
        enabled: bool,
        *,
        base_version: int | None = None,
        expect_enabled: bool | None = None,
    ) -> Agent:
        """Turn an agent on or off. The base checks run in the write."""
        return await AgentSwitch(self._db, self._events).set_enabled(
            agent_id,
            enabled,
            base_version=base_version,
            expect_enabled=expect_enabled,
        )

    async def delete(
        self,
        agent_id: str,
        base_version: int | None = None,
    ) -> list[str]:
        """Delete an agent.

        The sub-agents below it go too: each gets its own event. Return the
        IDs of every deleted agent, the agent first.
        """
        deleted = await self._db.run(
            lambda c: store.delete_agent(c, agent_id, base_version=base_version)
        )
        for one in deleted:
            self._events.publish(TOPIC, "deleted", one)
        return deleted

    async def versions(self, agent_id: str) -> list[VersionRecord]:
        """Every version of an agent, newest first."""
        return await self.reader.versions(agent_id)

    async def version(self, agent_id: str, version: int) -> AgentVersion:
        """One version of an agent."""
        return await self.reader.version(agent_id, version)

    async def diff(self, agent_id: str, old: int, new: int) -> list[FieldChange]:
        """The fields that differ between two versions."""
        return await self.reader.diff(agent_id, old, new)

    async def restore(
        self,
        agent_id: str,
        version: int,
        base_version: int | None = None,
        *,
        person: Person | None = None,
    ) -> Agent:
        """Save an earlier version as the new current version."""
        self.check((await self.version(agent_id, version)).definition)
        agent, changed = await self._db.run(
            lambda c: store.restore_version(
                c, agent_id, version, base_version=base_version, person=person
            )
        )
        if changed:
            self._publish("updated", agent)
        return agent

    async def reset_target(
        self, agent_id: str, defaults: dict[str, Any], keep: ResetKeep
    ) -> tuple[Agent, AgentDefinition, list[FieldChange]]:
        """The agent, its reset definition and the fields that would change.

        It saves nothing. ``defaults`` is the new-agent definition data.
        """
        agent, target = await self._db.run(
            lambda c: store.reset_target(c, agent_id, defaults, keep)
        )
        return agent, target, store.diff_definitions(agent.definition, target)

    async def reset(
        self,
        agent_id: str,
        defaults: dict[str, Any],
        keep: ResetKeep,
        base_version: int | None = None,
        *,
        person: Person | None = None,
    ) -> Agent:
        """Save the reset definition as a normal new version (an edit).

        A restore of the previous version undoes it.
        """

        def run(conn: Any) -> tuple[Agent, bool]:
            _, target = store.reset_target(conn, agent_id, defaults, keep)
            self.check(target)
            return store.update_agent(
                conn, agent_id, target, base_version=base_version, person=person
            )

        agent, changed = await self._db.run(run)
        if changed:
            self._publish("updated", agent)
        return agent
