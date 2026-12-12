"""``ManageComponent``: the management data for the ``manage`` tools.

Each method calls the same service code as the route of the management API
that shows the same data (``docs/api.md``):

- agents: ``AgentReader`` (read only) and the JSON forms of the agents API;
- rules: the rule store, and the backtest reader (``BacktestReader``), which
  the app binds to the backtest store of the pipeline harness;
- triggers, invocations, traces, the audit log and cost: the inspect
  queries, with the inspect views of the harnesses (``harness/views.py``);
- history: ``TurnHistory``, filtered by the agent ID;
- knowledge: ``KnowledgeService``;
- settings: ``settings_view``, which masks each API key;
- the HA catalogue: ``CatalogComponent.catalog``.

The component holds only these narrow handles. It never holds
``AgentService`` or another definition writer.

``redact`` replaces each secret value (the link secret and the API keys)
and each old approval action ID and tag in a result, at every depth. The tools
call it before they clip the result, so that a clip cannot leave part of a
secret. The component reads the link secret from its file on start, with
the function of the link component. It does not hold the link component,
because that component can turn agents on and off (``AgentSwitch``).

A handle is resolved when a tool runs. A service that is not running gives
``ToolUnavailableError``. An item that does not exist gives ``StoreError``.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents import AgentReader
from hagent_app.agents.api import agent_json, version_json
from hagent_app.agents.models import AgentError
from hagent_app.inspection import queries
from hagent_app.inspection.api import cost_since, redact_secrets_text
from hagent_app.link.secret import load_or_create_secret
from hagent_app.scheduler.redact import redact as redact_approval_ids
from hagent_app.settings.api import settings_view
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.ha_catalog import CatalogComponent
    from hagent_app.harness.views import TraceView
    from hagent_app.knowledge import KnowledgeComponent
    from hagent_app.pipeline.rules.store import RuleStore
    from hagent_app.pipeline.turns.history import TurnHistory
    from hagent_app.settings import SettingsComponent
    from hagent_app.storage import Database


class BacktestReader(Protocol):
    """The read functions of the backtests and the trials of the rules of
    an agent (TASK-243). The pipeline harness holds them
    (``pipeline/backtest/store.py``). The app gives them to the component,
    so that the surface imports no harness module."""

    def list_backtests(
        self, conn: sqlite3.Connection, agent_id: str, rule_id: str, /
    ) -> list[dict[str, Any]]: ...

    def get_backtest(
        self, conn: sqlite3.Connection, agent_id: str, backtest_id: str, /
    ) -> dict[str, Any] | None: ...

    def list_trials(
        self, conn: sqlite3.Connection, agent_id: str, rule_id: str, /
    ) -> list[dict[str, Any]]: ...


def _not_running(what: str) -> ToolUnavailableError:
    return ToolUnavailableError(f"the {what} are not available")


class ManageComponent:
    """The read view of the management data. Register it as a component."""

    name = "manage"

    def __init__(  # noqa: PLR0913 - keyword-only handles
        self,
        *,
        settings: SettingsComponent,
        catalog: CatalogComponent,
        knowledge: KnowledgeComponent,
        history: TurnHistory,
        rules: RuleStore,
        backtests: BacktestReader,
        views: Sequence[TraceView],
    ) -> None:
        self._settings = settings
        # The next due times of the triggers (TASK-160). The app sets it.
        self.next_due: (
            Callable[[str | None], Awaitable[dict[str, str | None]]] | None
        ) = None
        self._catalog = catalog
        self._knowledge = knowledge
        self._history = history
        self._rules = rules
        self._backtests = backtests
        # The inspect views of the harnesses, as in the inspect component.
        self._views = tuple(views)
        self._link_secret = ""
        self._db: Database | None = None
        self._agents: AgentReader | None = None

    async def start(self, ctx: AppContext) -> None:
        """Bind to the database."""
        self._db = ctx.db
        self._agents = AgentReader(ctx.db)
        # The link component starts first and creates the file.
        self._link_secret = await asyncio.to_thread(
            load_or_create_secret, ctx.config.data_dir
        )

    async def stop(self) -> None:
        """Release the database."""
        self._db = None
        self._agents = None

    # ---------------------------------------------------------- helpers

    def secrets(self) -> list[str]:
        """The secret values that ``redact`` replaces: the link secret, the
        HA access token and every API key, also a shadowed fallback key."""
        values = [self._link_secret, *self._settings.secret_values()]
        return [v for v in values if v]

    def redact(self, data: Any) -> Any:
        """A copy of the data with each secret value replaced."""
        text = json.dumps(redact_approval_ids(data), ensure_ascii=False, default=str)
        return json.loads(redact_secrets_text(text, self.secrets()))

    def _reader(self) -> AgentReader:
        if self._agents is None:
            what = "agents"
            raise _not_running(what)
        return self._agents

    async def _run(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        if self._db is None:
            what = "management data"
            raise _not_running(what)
        return await self._db.run(fn)

    async def _require_agent(self, agent_id: str) -> None:
        if await self._reader().get(agent_id) is None:
            raise StoreError("agent_not_found", "the agent does not exist")

    # ----------------------------------------------------------- agents

    async def list_agents(self) -> list[dict[str, Any]]:
        agents = await self._reader().list_agents()
        items = []
        for agent in agents:
            data = agent_json(agent)
            del data["definition"], data["prompts"]
            items.append(data)
        return items

    async def get_agent(self, agent_id: str) -> dict[str, Any]:
        agent = await self._reader().get(agent_id)
        if agent is None:
            raise StoreError("agent_not_found", "the agent does not exist")
        return agent_json(
            agent, self._settings.harness(agent.definition.kind).prompt_text
        )

    async def list_versions(self, agent_id: str) -> list[dict[str, Any]]:
        try:
            versions = await self._reader().versions(agent_id)
        except AgentError as err:
            raise StoreError(err.code, err.message) from err
        return [version_json(v, definition=False) for v in versions]

    async def get_version(self, agent_id: str, version: int) -> dict[str, Any]:
        try:
            found = await self._reader().version(agent_id, version)
        except AgentError as err:
            raise StoreError(err.code, err.message) from err
        return version_json(found)

    async def diff_versions(
        self, agent_id: str, old: int, new: int
    ) -> list[dict[str, Any]]:
        try:
            changes = await self._reader().diff(agent_id, old, new)
        except AgentError as err:
            raise StoreError(err.code, err.message) from err
        return [{"path": c.path, "old": c.old, "new": c.new} for c in changes]

    async def definition_text(self, agent_id: str, field: str) -> dict[str, Any]:
        agent = await self._reader().get(agent_id)
        if agent is None:
            raise StoreError("agent_not_found", "the agent does not exist")
        value: Any = agent.definition.to_data()
        for part in field.split("."):
            if isinstance(value, dict) and part in value:
                value = value[part]
            elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                raise StoreError("field_not_found", f"the definition has no {field}")
        if not isinstance(value, str):
            raise StoreError("not_text", f"{field} is not a text field")
        return {"text": value, "version": agent.version}

    # ------------------------------------------------------------ rules

    async def list_rules(self, agent_id: str) -> list[dict[str, Any]]:
        await self._require_agent(agent_id)
        return await self._rules.list_items(agent_id, "rule")

    async def get_rule(
        self, agent_id: str, rule_id: str, version: int | None
    ) -> dict[str, Any]:
        await self._require_agent(agent_id)
        stats = await self._rules.rule_stats(agent_id, rule_id)
        if not stats:
            raise StoreError("rule_not_found", "the agent has no rule with this ID")
        chosen = int(stats["current_version"]) if version is None else version
        spec = await self._rules.get_spec(agent_id, rule_id, chosen)
        if spec is None:
            raise StoreError("version_not_found", f"the rule has no version {chosen}")
        return {**stats, "id": rule_id, "spec_version": chosen, "spec": spec}

    async def list_backtests(self, agent_id: str, rule_id: str) -> list[dict[str, Any]]:
        await self._require_agent(agent_id)
        items: list[dict[str, Any]] = await self._run(
            lambda c: self._backtests.list_backtests(c, agent_id, rule_id)
        )
        return items

    async def get_backtest(self, agent_id: str, backtest_id: str) -> dict[str, Any]:
        await self._require_agent(agent_id)
        found: dict[str, Any] | None = await self._run(
            lambda c: self._backtests.get_backtest(c, agent_id, backtest_id)
        )
        if found is None:
            raise StoreError("backtest_not_found", "no backtest with this ID")
        return found

    async def list_trials(self, agent_id: str, rule_id: str) -> list[dict[str, Any]]:
        await self._require_agent(agent_id)
        items: list[dict[str, Any]] = await self._run(
            lambda c: self._backtests.list_trials(c, agent_id, rule_id)
        )
        return items

    # ---------------------------------------------------------- inspect

    async def triggers(self, agent_id: str | None) -> dict[str, Any]:
        data: dict[str, Any] = await self._run(lambda c: queries.triggers(c, agent_id))
        due = {} if self.next_due is None else await self.next_due(agent_id)
        for item in data["items"]:
            item["next_due_at"] = due.get(item["id"])
        return data

    async def list_invocations(
        self, filters: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        chosen = queries.InvocationFilter(**filters)
        items: list[dict[str, Any]] = await self._run(
            lambda c: queries.list_invocations(c, chosen, self._views)
        )
        return items

    async def trace(self, invocation_id: str) -> dict[str, Any]:
        found: dict[str, Any] | None = await self._run(
            lambda c: queries.invocation_trace(c, invocation_id, self._views)
        )
        if found is None:
            raise StoreError("invocation_not_found", "no invocation with this ID")
        return found

    async def audit(self, filters: Mapping[str, Any]) -> list[dict[str, Any]]:
        chosen = queries.AuditFilter(**filters)
        items: list[dict[str, Any]] = await self._run(
            lambda c: queries.list_audit(c, chosen)
        )
        return items

    async def cost(self, days: int, agent_id: str | None) -> dict[str, Any]:
        since = cost_since(days)
        data: dict[str, Any] = await self._run(
            lambda c: queries.cost(c, since, agent_id)
        )
        return {"days": days, "since": since, **data}

    # ---------------------------------------------------------- history

    async def search_history(
        self,
        agent_id: str,
        query: str,
        filters: Mapping[str, Any],
        limit: int,
        charge_agent_id: str,
    ) -> list[dict[str, Any]]:
        await self._require_agent(agent_id)
        # The query embedding counts towards the agent that searches.
        return await self._history.search(
            agent_id, query, filters, limit, charge_agent_id=charge_agent_id
        )

    async def read_turn(self, agent_id: str, turn_id: str) -> dict[str, Any]:
        found = await self._history.read_turn(agent_id, turn_id)
        if found is None:
            raise StoreError("turn_not_found", "the agent has no turn with this ID")
        return found

    # -------------------------------------------------------- knowledge

    def _stores(self, kind: str) -> Any:
        """The stores of the type of the calling agent. A manage tool
        reaches no other store (TASK-231.6)."""
        service = self._knowledge.running_service()
        if service is None:
            what = "knowledge stores"
            raise _not_running(what)
        return service.for_kind(kind)

    async def list_stores(self, kind: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = await self._stores(kind).stores()
        return items

    async def list_items(self, kind: str, store_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = await self._stores(kind).list_items(store_id)
        return items

    async def read_item(
        self, kind: str, store_id: str, path: str, section: str | None
    ) -> dict[str, Any]:
        item: dict[str, Any] = await self._stores(kind).read(store_id, path, section)
        return item

    async def file_text(self, kind: str, store_id: str, path: str) -> dict[str, Any]:
        state = await self._stores(kind).file_state(store_id, path)
        if state is None:
            raise StoreError("not_found", "the item does not exist")
        return {"text": state["content"], "version": state["version"]}

    async def search_knowledge(
        self,
        kind: str,
        store_ids: list[str] | None,
        query: str,
        limit: int,
        agent_id: str,
    ) -> list[dict[str, Any]]:
        stores = self._stores(kind)
        ids = store_ids
        if ids is None:
            ids = [s["id"] for s in await stores.stores()]
        # The query embedding counts towards the agent that searches.
        hits: list[dict[str, Any]] = await stores.search(
            ids, query, limit, agent_id=agent_id
        )
        return hits

    # ------------------------------------------------ settings and HA

    async def settings(self) -> dict[str, Any]:
        try:
            return settings_view(self._settings)
        except RuntimeError as err:
            what = "settings"
            raise _not_running(what) from err

    async def ha_catalog(self) -> dict[str, Any]:
        try:
            return await self._catalog.catalog()
        except RuntimeError as err:
            what = "HA catalogue data"
            raise _not_running(what) from err
