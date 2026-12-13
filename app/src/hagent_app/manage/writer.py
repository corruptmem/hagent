"""``ManageWriterComponent``: the write path of the ``manage`` change tools.

Task-31.2. Each change uses the same service code as the management API
route that makes the same change (``docs/api.md``):

- agents: ``AgentService`` of the agents component, the definition parser
  and the new-agent defaults of the agents API;
- rules and triggers: the agent state store of the
  ``self`` tools (``SchedulerStateStore``), with the target agent ID;
- knowledge stores and files: ``KnowledgeService``;
- settings: ``parse_patch`` and ``apply_settings_change`` of the settings
  API. API keys are not settings: no change tool can read or set a key.

A ``plan_*`` method only reads. It validates, merges the change into the
current state, computes the diff and returns a ``ChangePlan``. ``apply``
checks the base token of the plan again and writes the frozen payload.
Where the service takes a base version (agents, files), the check and the
write use one transaction. Then ``apply`` writes a row of
``manage_changes`` with the acting agent. The columns
``approval_request_id`` and ``approved_by`` stay for old rows; the app no
longer fills them (TASK-159).

The component is the only handle of the tool services that holds a
definition writer. The executor gives it to a tool only when the
definition turns on the ``manage`` group. ``ManageComponent`` (the read
view) stays free of writers.
"""

from __future__ import annotations

import difflib
import json
import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.agents.definition import MachineLimits, RemoteSettings
from hagent_app.agents.models import Agent, AgentError
from hagent_app.agents.store import diff_definitions, flatten_paths, parse_definition
from hagent_app.common.author import authored
from hagent_app.scheduler import store as scheduler_store
from hagent_app.settings.api import (
    SettingsModelUnknownError,
    apply_settings_change,
    check_skill_names,
)
from hagent_app.settings.model import Actor, SettingsPatchError, parse_patch
from hagent_app.settings.service import (
    SettingsConflictError,
    SettingsPersonOnlyError,
)
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.tools.manage_change import (
    ChangePlan,
    ChangeRecord,
    ItemKind,
    TargetKind,
)
from hagent_app.tools.stores import AgentStateStore, Guard, StoreError

if TYPE_CHECKING:
    from hagent_app.agents import AgentsComponent
    from hagent_app.agents.service import AgentService
    from hagent_app.app import AppContext
    from hagent_app.knowledge import KnowledgeComponent
    from hagent_app.knowledge.type_stores import AgentTypeStores
    from hagent_app.settings import SettingsComponent
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# A string change with a line break, or longer than this, also gets a
# unified diff, so that the audit log shows the changed lines.
UNIFIED_FROM = 200
# The base token keys of an item, by kind.
_RULE_BASE = ("state", "current_version", "latest_version", "spec")
# The change action of each rule state (``rule.<action>``).
_RULE_STATE_ACTIONS = {"active": "enable", "shadow": "shadow", "off": "disable"}
_ITEM_BASE = ("enabled", "spec", "updated_at")
_STORE_BASE = ("name", "description", "size_limit")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _text(value: Any) -> str:
    """Canonical JSON text."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def merge_patch(target: Any, patch: Any) -> Any:
    """Apply a JSON merge patch (RFC 7386). Return a new value."""
    if not isinstance(patch, Mapping):
        return json.loads(json.dumps(patch))
    result = dict(target) if isinstance(target, Mapping) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


def unified_lines(before: str, after: str) -> list[str]:
    """A unified diff of two texts, one list item for each diff line.

    The items hold no line break, so a last line without a line break
    cannot join the next diff line (task-31.2 review L1). A change of the
    final line break alone gets a marker line, as in ``diff``.
    """
    lines = list(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile="old",
            tofile="new",
            lineterm="",
        )
    )
    old_end = before.endswith("\n")
    new_end = after.endswith("\n")
    if before and after and old_end != new_end:
        if not lines:
            lines = ["--- old", "+++ new"]
        side = "old" if not old_end else "new"
        lines.append(f"\\ No newline at end of the {side} text")
    return lines


def _change(path: str, old: Any, new: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"path": path, "old": old, "new": new}
    texts = [v for v in (old, new) if isinstance(v, str)]
    if texts and any("\n" in t or len(t) > UNIFIED_FROM for t in texts):
        before = old if isinstance(old, str) else ""
        after = new if isinstance(new, str) else ""
        data["unified"] = unified_lines(before, after)
    return data


def field_changes(old: Any, new: Any) -> list[dict[str, Any]]:
    """The changed fields between two JSON values, sorted by path.

    The paths are those of the definition diff (``flatten_paths``).
    """
    a: dict[str, Any] = {}
    b: dict[str, Any] = {}
    if old is not None:
        flatten_paths(old, "", a)
    if new is not None:
        flatten_paths(new, "", b)
    return [
        _change(path, a.get(path), b.get(path))
        for path in sorted(a.keys() | b.keys())
        if a.get(path) != b.get(path)
    ]


def _store_error(err: AgentError) -> StoreError:
    """The error of the agents API, with its details, for the agent."""
    message = err.message
    if isinstance(err.details, list) and err.details:
        parts = []
        for item in err.details[:8]:
            if isinstance(item, Mapping):
                loc = ".".join(str(p) for p in item.get("loc", [])) or "definition"
                parts.append(f"{loc}: {item.get('msg')}")
        if parts:
            message += ": " + "; ".join(parts)
    elif isinstance(err.details, Mapping) and err.details:
        message += f" ({_text(err.details)})"
    return StoreError(err.code, message)


def _plan(  # noqa: PLR0913 - one argument per plan field
    action: str,
    kind: TargetKind,
    target_id: str | None,
    *,
    payload: Any,
    base: Any,
    changes: list[dict[str, Any]],
    target: dict[str, Any],
    path: str | None = None,
    owner_id: str | None = None,
    store_kind: str | None = None,
) -> ChangePlan:
    if not changes:
        raise StoreError("no_change", "the change does not change anything")
    diff = {
        "action": action,
        "target": {"kind": kind, **target},
        "changes": changes,
    }
    return ChangePlan(
        action=action,
        target_kind=kind,
        target_id=target_id,
        payload_json=_text(payload),
        base_json=_text(base),
        diff_json=_text(diff),
        target_path=path,
        owner_id=owner_id,
        store_kind=store_kind,
    )


def _stale(message: str) -> StoreError:
    return StoreError("stale", message)


def _refuse_builtin_store(store: Mapping[str, Any]) -> None:
    """Refuse a change of a built-in store in the plan step (task-31.3).

    The knowledge service refuses the write too. This check gives the agent
    the error before the change runs.
    """
    if store.get("builtin"):
        raise StoreError(
            "builtin_store", "the app writes this built-in store; it cannot be changed"
        )


class ManageWriterComponent:
    """The ``ManageWriter`` of the app. Register it as a component."""

    name = "manage_writer"

    def __init__(
        self,
        *,
        agents: AgentsComponent,
        settings: SettingsComponent,
        knowledge: KnowledgeComponent,
        agent_state: Callable[[], AgentStateStore | None],
    ) -> None:
        self._agents = agents
        self._settings = settings
        self._knowledge = knowledge
        self._agent_state = agent_state
        self._db: Database | None = None

    async def start(self, ctx: AppContext) -> None:
        """Bind to the database."""
        self._db = ctx.db

    async def stop(self) -> None:
        """Release the database."""
        self._db = None

    # ---------------------------------------------------------- handles

    def _service(self) -> AgentService:
        try:
            return self._agents.service()
        except Exception as err:
            msg = "the agents are not available"
            raise ToolUnavailableError(msg) from err

    def _store(self) -> AgentStateStore:
        store = self._agent_state()
        if store is None:
            msg = "the rules and triggers are not available"
            raise ToolUnavailableError(msg)
        return store

    def _stores(self, kind: str) -> AgentTypeStores:
        """The stores of the type of the calling agent. A manage tool
        reaches no other store (TASK-231.6)."""
        service = self._knowledge.running_service()
        if service is None:
            msg = "the knowledge stores are not available"
            raise ToolUnavailableError(msg)
        return service.for_kind(kind)

    async def _find(self, agent_id: str) -> Agent | None:
        try:
            return await self._service().reader.get(agent_id)
        except AgentError as err:
            raise _store_error(err) from err

    async def agent(self, agent_id: str) -> Agent:
        """The live agent. Raise ``StoreError`` if it does not exist."""
        agent = await self._find(agent_id)
        if agent is None:
            raise StoreError("agent_not_found", "the agent does not exist")
        return agent

    # ----------------------------------------------------------- agents

    def _parse(self, data: Any) -> Any:
        """Parse and check a definition as a save of the agents API does:
        the schema, then the checks against outside data (the cache
        lifetime table)."""
        try:
            definition = parse_definition(_text(data))
            self._service().check(definition)
        except AgentError as err:
            raise _store_error(err) from err
        return definition

    @staticmethod
    def _keep_limits(before: MachineLimits, after: MachineLimits) -> None:
        """Only a person sets the limits of a machine (TASK-210.30). A create
        through the tools takes the settings; a copy keeps the limits that a
        person set for the source."""
        if before != after:
            raise StoreError(
                "person_only_field",
                "only a person changes machine.limits, the memory, CPU and disk "
                "of the machine of an agent: a person changes it in the "
                "management UI",
            )

    @staticmethod
    def _keep_egress(before: Sequence[str], after: Sequence[str]) -> None:
        """Only a person changes the hosts that a machine can reach
        (design-machine section 10, TASK-210.39). An agent cannot give a new or
        another agent a way out. ``PERSON_ONLY_FIELDS`` of the tools covers only
        an update; this check also covers a create and a copy."""
        if tuple(before) != tuple(after):
            raise StoreError(
                "person_only_field",
                "only a person changes machine.egress, the hosts that the machine "
                "of an agent can reach: a person changes it in the management UI",
            )

    @staticmethod
    def _keep_judge(before: bool, after: bool) -> None:
        """Only a person turns the trajectory judge of a code agent off
        (TASK-242). A create through the tools takes the default (on); a
        copy of an agent with the judge off is refused, so that no agent
        makes a new agent with less oversight."""
        if before != after:
            raise StoreError(
                "person_only_field",
                "only a person changes trajectory_judge, the switch of the "
                "trajectory judge of an agent: a person changes it in the "
                "management UI",
            )

    @staticmethod
    def _keep_remote(
        before: RemoteSettings | None, after: RemoteSettings | None
    ) -> None:
        """Only a person sets the remote of a code agent (TASK-66.11.1): an
        agent could else push the data of the home to another repository,
        or confirm a public one (``allow_public``). A copy has no remote
        (``agents.store.copy_agent``)."""
        if before != after:
            raise StoreError(
                "person_only_field",
                "only a person changes remote, the GitHub repository that gets "
                "the push of an agent: a person changes it in the management UI",
            )

    @staticmethod
    def _keep_machine_repos(
        before: Mapping[str, Any], after: Mapping[str, Any]
    ) -> None:
        """Only a person sets the remotes of the mirrors of a machine agent
        (TASK-241.7), for the reason of ``_keep_remote``. A copy has none
        (``agents.store.copy_agent``)."""
        if dict(before) != dict(after):
            raise StoreError(
                "person_only_field",
                "only a person changes machine.repos, the GitHub repositories "
                "that get the push of the repositories of a machine: a person "
                "changes it in the management UI",
            )

    async def plan_create_agent(self, patch: Mapping[str, Any]) -> ChangePlan:
        """A new agent from the new-agent defaults and the merge patch."""
        kind = patch.get("kind")
        defaults = self._agents.new_agent_defaults(
            kind if isinstance(kind, str) else None
        )
        definition = self._parse(merge_patch(defaults, patch))
        self._keep_egress((), definition.machine.egress)
        self._keep_limits(MachineLimits(), definition.machine.limits)
        self._keep_judge(True, definition.trajectory_judge.enabled)
        self._keep_remote(None, definition.remote)
        self._keep_machine_repos({}, definition.machine.repos)
        data = definition.to_data()
        return _plan(
            "agent.create",
            "agent",
            None,
            payload=data,
            base=None,
            changes=field_changes(None, data),
            target={"name": definition.name},
        )

    async def plan_update_agent(
        self, agent_id: str, base_version: int, patch: Mapping[str, Any]
    ) -> ChangePlan:
        """A new definition version. The draft check of the agents API runs."""
        agent = await self.agent(agent_id)
        if agent.version != base_version:
            msg = (
                f"the current version is {agent.version}, "
                f"not the base version {base_version}"
            )
            raise StoreError("version_conflict", msg)
        definition = self._parse(merge_patch(agent.definition.to_data(), patch))
        self._keep_egress(agent.definition.machine.egress, definition.machine.egress)
        self._keep_limits(agent.definition.machine.limits, definition.machine.limits)
        self._keep_judge(
            agent.definition.trajectory_judge.enabled,
            definition.trajectory_judge.enabled,
        )
        self._keep_remote(agent.definition.remote, definition.remote)
        self._keep_machine_repos(
            agent.definition.machine.repos, definition.machine.repos
        )
        try:
            await self._service().reader.check_draft(agent_id, definition)
        except AgentError as err:
            raise _store_error(err) from err
        changes = [
            _change(c.path, c.old, c.new)
            for c in diff_definitions(agent.definition, definition)
        ]
        return _plan(
            "agent.update",
            "agent",
            agent_id,
            payload=definition.to_data(),
            base={"version": agent.version},
            changes=changes,
            target={"id": agent_id, "name": agent.name, "version": agent.version},
        )

    async def plan_copy_agent(self, agent_id: str, name: str | None) -> ChangePlan:
        """A copy of an agent at its current version."""
        agent = await self.agent(agent_id)
        self._keep_egress((), agent.definition.machine.egress)
        self._keep_judge(True, agent.definition.trajectory_judge.enabled)
        new_name = name if name is not None else f"(a free name from {agent.name!r})"
        return _plan(
            "agent.copy",
            "agent",
            agent_id,
            payload={"name": name},
            base={"version": agent.version},
            changes=[_change("copy.name", None, new_name)],
            target={"id": agent_id, "name": agent.name, "version": agent.version},
        )

    async def plan_agent_enabled(self, agent_id: str, enabled: bool) -> ChangePlan:
        """Turn an agent on or off."""
        agent = await self.agent(agent_id)
        changes = (
            [_change("enabled", agent.enabled, enabled)]
            if agent.enabled != enabled
            else []
        )
        return _plan(
            "agent.enable" if enabled else "agent.disable",
            "agent",
            agent_id,
            payload={"enabled": enabled},
            base={"version": agent.version, "enabled": agent.enabled},
            changes=changes,
            target={"id": agent_id, "name": agent.name, "version": agent.version},
        )

    async def plan_delete_agent(
        self, agent_id: str, private_store: Literal["keep", "delete"]
    ) -> ChangePlan:
        """Delete an agent."""
        agent = await self.agent(agent_id)
        changes = [_change("deleted", False, True)]
        if agent.private_store is not None:
            changes.append(
                _change("private_store", agent.private_store.name, private_store)
            )
        return _plan(
            "agent.delete",
            "agent",
            agent_id,
            payload={"private_store": private_store},
            base={"version": agent.version},
            changes=changes,
            target={"id": agent_id, "name": agent.name, "version": agent.version},
        )

    async def _apply_agent(
        self, plan: ChangePlan
    ) -> tuple[dict[str, Any], str | None, int | None]:
        service = self._service()
        payload = plan.payload
        base = plan.base
        try:
            if plan.action == "agent.create":
                agent = await service.create(self._parse(payload))
                return _agent_result(agent), agent.id, agent.version
            target = plan.target_id or ""
            if plan.action == "agent.update":
                agent = await service.update(
                    target, self._parse(payload), base_version=base["version"]
                )
                return _agent_result(agent), target, agent.version
            # The service checks the base version in its write transaction.
            if plan.action == "agent.copy":
                agent = await service.copy(
                    target, payload["name"], base_version=base["version"]
                )
                return _agent_result(agent), agent.id, agent.version
            if plan.action in {"agent.enable", "agent.disable"}:
                agent = await service.set_enabled(
                    target,
                    payload["enabled"],
                    base_version=base["version"],
                    expect_enabled=base["enabled"],
                )
                return _agent_result(agent), target, agent.version
            await service.delete(
                target, payload["private_store"], base_version=base["version"]
            )
        except AgentError as err:
            if err.code in {"version_conflict", "agent_not_found"}:
                msg = "the agent definition changed"
                raise _stale(msg) from err
            raise _store_error(err) from err
        else:
            return {"deleted": target}, target, None

    # ---------------------------------------------- rules and triggers

    async def _item(self, agent: Agent, kind: ItemKind, item_id: str) -> dict[str, Any]:
        for item in await self._store().list_items(agent.id, kind):
            if item.get("id") == item_id:
                return item
        raise StoreError("not_found", f"the agent has no {kind} {item_id}")

    @staticmethod
    def _item_base(
        agent: Agent, kind: ItemKind, item: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        """The definition version of the agent and the item fields.

        The spec passed the scope of that definition version. A change of
        the definition after the plan step makes the plan stale.
        """
        base: dict[str, Any] = {"agent_version": agent.version}
        if item is not None:
            keys = _RULE_BASE if kind == "rule" else _ITEM_BASE
            base["item"] = {k: item.get(k) for k in keys}
        return base

    @staticmethod
    def _item_target(agent: Agent, item_id: str | None) -> dict[str, Any]:
        target: dict[str, Any] = {"agent_id": agent.id, "agent_name": agent.name}
        if item_id is not None:
            target["id"] = item_id
        return target

    async def plan_create_item(
        self, agent: Agent, kind: ItemKind, spec: Mapping[str, Any]
    ) -> ChangePlan:
        """A new item with a spec that passed the check of the ``self`` tools."""
        return _plan(
            f"{kind}.create",
            kind,
            None,
            payload={"spec": dict(spec)},
            base=self._item_base(agent, kind, None),
            changes=field_changes(None, {"spec": dict(spec)}),
            target=self._item_target(agent, None),
            owner_id=agent.id,
        )

    async def plan_update_item(
        self, agent: Agent, kind: ItemKind, item_id: str, spec: Mapping[str, Any]
    ) -> ChangePlan:
        """A new spec for an item of the agent."""
        item = await self._item(agent, kind, item_id)
        return _plan(
            f"{kind}.update",
            kind,
            item_id,
            payload={"spec": dict(spec)},
            base=self._item_base(agent, kind, item),
            changes=field_changes({"spec": item.get("spec")}, {"spec": dict(spec)}),
            target=self._item_target(agent, item_id),
            owner_id=agent.id,
        )

    async def plan_rule_state(
        self, agent: Agent, rule_id: str, state: str
    ) -> ChangePlan:
        """Set a rule to ``active``, ``shadow`` or ``off`` (design 10.9)."""
        item = await self._item(agent, "rule", rule_id)
        old = item.get("state")
        return _plan(
            f"rule.{_RULE_STATE_ACTIONS[state]}",
            "rule",
            rule_id,
            payload={"state": state},
            base=self._item_base(agent, "rule", item),
            changes=[] if old == state else [_change("state", old, state)],
            target=self._item_target(agent, rule_id),
            owner_id=agent.id,
        )

    async def plan_item_enabled(
        self, agent: Agent, kind: ItemKind, item_id: str, enabled: bool
    ) -> ChangePlan:
        """Turn an item on or off. A rule moves to ``active`` or ``off``."""
        item = await self._item(agent, kind, item_id)
        if kind == "rule":
            new = "active" if enabled else "off"
            old = item.get("state")
            changes = [] if old == new else [_change("state", old, new)]
        else:
            old_enabled = bool(item.get("enabled"))
            changes = (
                []
                if old_enabled == enabled
                else [_change("enabled", old_enabled, enabled)]
            )
        return _plan(
            f"{kind}.{'enable' if enabled else 'disable'}",
            kind,
            item_id,
            payload={"enabled": enabled},
            base=self._item_base(agent, kind, item),
            changes=changes,
            target=self._item_target(agent, item_id),
            owner_id=agent.id,
        )

    async def plan_delete_item(
        self, agent: Agent, kind: ItemKind, item_id: str
    ) -> ChangePlan:
        """Delete an item of the agent."""
        item = await self._item(agent, kind, item_id)
        return _plan(
            f"{kind}.delete",
            kind,
            item_id,
            payload={},
            base=self._item_base(agent, kind, item),
            changes=field_changes({"spec": item.get("spec")}, None),
            target=self._item_target(agent, item_id),
            owner_id=agent.id,
        )

    @staticmethod
    def _item_guard(plan: ChangePlan) -> Guard:
        """The base-token check of an item change, for the write transaction.

        It reads the owner agent and the item with SQL in the database call
        of the write, so that no other write can come between the check and
        the write (review M1). It raises ``StoreError`` ``stale``.
        """
        # ty: the callers send only a plan with an item kind.
        kind: ItemKind = plan.target_kind  # type: ignore[assignment]  # ty: ignore[invalid-assignment]
        owner = plan.owner_id or ""
        item_id = plan.target_id
        base = plan.base

        def guard(conn: sqlite3.Connection) -> None:
            row = conn.execute(
                "SELECT current_version, deleted_at FROM agents WHERE id = ?",
                (owner,),
            ).fetchone()
            if row is None or row["deleted_at"] is not None:
                msg = "the agent was deleted"
                raise _stale(msg)
            if row["current_version"] != base.get("agent_version"):
                msg = "the agent definition changed"
                raise _stale(msg)
            if item_id is None:
                return
            current: dict[str, Any] | None
            if kind == "rule":
                rule = conn.execute(
                    "SELECT r.state, r.current_version, r.latest_version, v.spec"
                    " FROM rules r JOIN rule_versions v ON v.rule_id = r.id"
                    " AND v.version = r.current_version"
                    " WHERE r.id = ? AND r.agent_id = ? AND r.deleted_at IS NULL",
                    (item_id, owner),
                ).fetchone()
                current = (
                    None
                    if rule is None
                    else {
                        "state": rule["state"],
                        "current_version": rule["current_version"],
                        "latest_version": rule["latest_version"],
                        "spec": json.loads(rule["spec"]),
                    }
                )
            else:
                item = scheduler_store.get_item(conn, item_id)
                current = (
                    None
                    if item is None or item.agent_id != owner or item.kind != kind
                    else {
                        "enabled": item.enabled,
                        "spec": item.spec,
                        "updated_at": item.updated_at,
                    }
                )
            if current is None:
                msg = f"the {kind} was deleted"
                raise _stale(msg)
            if json.loads(_text(current)) != base.get("item"):
                msg = f"the {kind} changed"
                raise _stale(msg)

        return guard

    async def _apply_item(
        self, plan: ChangePlan
    ) -> tuple[dict[str, Any], str | None, int | None]:
        # ty: the callers send only a plan with an item kind.
        kind: ItemKind = plan.target_kind  # type: ignore[assignment]  # ty: ignore[invalid-assignment]
        owner = plan.owner_id or ""
        store = self._store()
        payload = plan.payload
        # The guard checks the base token in the database call of the write.
        guard = self._item_guard(plan)
        if plan.target_id is None:
            created = await store.create(owner, kind, payload["spec"], guard=guard)
            return created, _item_id(created), _item_version(created)
        item_id = plan.target_id
        if plan.action.endswith(".update"):
            updated = await store.update(
                owner, kind, item_id, payload["spec"], guard=guard
            )
            return updated, item_id, _item_version(updated)
        if plan.action.endswith(".delete"):
            await store.delete(owner, kind, item_id, guard=guard)
            return {"deleted": item_id}, item_id, None
        if "state" in payload:
            result = await store.set_rule_state(
                owner, item_id, payload["state"], guard=guard
            )
            return dict(result), item_id, None
        await store.set_enabled(owner, kind, item_id, payload["enabled"], guard=guard)
        return {"item_id": item_id, "enabled": payload["enabled"]}, item_id, None

    # -------------------------------------------------------- knowledge

    async def plan_create_store(
        self, kind: str, name: str, description: str, size_limit: int | None
    ) -> ChangePlan:
        """A new shared store. The name and limit checks of the API run."""
        service = self._stores(kind)
        service.check_store_fields(name, size_limit)
        payload = {"name": name, "description": description, "size_limit": size_limit}
        return _plan(
            "store.create",
            "store",
            None,
            payload=payload,
            base=None,
            changes=field_changes(None, payload),
            target={"name": name},
            store_kind=kind,
        )

    async def plan_update_store(
        self,
        kind: str,
        store_id: str,
        name: str | None,
        description: str | None,
        size_limit: int | None,
    ) -> ChangePlan:
        """New store fields. The name and limit checks of the API run."""
        service = self._stores(kind)
        service.check_store_fields(name, size_limit)
        current = await service.store(store_id)
        _refuse_builtin_store(current)
        new = {
            "name": current["name"] if name is None else name,
            "description": (
                current["description"] if description is None else description
            ),
            "size_limit": current["size_limit"] if size_limit is None else size_limit,
        }
        base = {k: current[k] for k in _STORE_BASE}
        return _plan(
            "store.update",
            "store",
            store_id,
            payload={
                "name": name,
                "description": description,
                "size_limit": size_limit,
            },
            base=base,
            changes=field_changes(base, new),
            target={"id": store_id, "name": current["name"]},
            store_kind=kind,
        )

    async def plan_write_file(
        self,
        kind: str,
        store_id: str,
        path: str,
        content: str,
        base_version: int | None,
    ) -> ChangePlan:
        """The whole new text of a file, against the version that was read."""
        service = self._stores(kind)
        store = await service.store(store_id)
        _refuse_builtin_store(store)
        current = await service.file_state(store_id, path)
        if current is not None and current["kind"] != "file":
            raise StoreError(
                "document_read_only", "documents cannot be changed this way"
            )
        if current is None and base_version is not None:
            raise StoreError("not_found", "the file does not exist")
        if current is not None and base_version is None:
            raise StoreError(
                "file_exists",
                f"the file exists at version {current['version']}; give "
                "base_version to change it",
            )
        if current is not None and current["version"] != base_version:
            raise StoreError(
                "version_conflict",
                f"the file is at version {current['version']}, not {base_version}",
            )
        old = None if current is None else current["content"]
        return _plan(
            "file.write" if current is not None else "file.create",
            "file",
            store_id,
            payload={"content": content},
            base={"version": base_version},
            changes=[_change("content", old, content)] if old != content else [],
            target={"id": store_id, "store_name": store["name"], "path": path},
            path=path,
            store_kind=kind,
        )

    async def _apply_knowledge(
        self, plan: ChangePlan, record: ChangeRecord
    ) -> tuple[dict[str, Any], str | None, int | None]:
        # The view checks the type of the store again: the operator can
        # change it after the plan step.
        service = self._stores(plan.store_kind or "")
        payload = plan.payload
        if plan.action == "store.create":
            store = await service.create_store(
                payload["name"], payload["description"], payload["size_limit"]
            )
            return store, store["id"], None
        store_id = plan.target_id or ""
        if plan.action == "store.update":
            try:
                # The service checks the base fields in its write transaction.
                store = await service.update_store(
                    store_id,
                    name=payload["name"],
                    description=payload["description"],
                    size_limit=payload["size_limit"],
                    expected=plan.base,
                )
            except StoreError as err:
                if err.code in {"stale", "not_found"}:
                    msg = "the store changed"
                    raise _stale(msg) from err
                raise
            return store, store_id, None
        try:
            # The service checks the base version in the write transaction.
            result = await service.put_file(
                store_id,
                plan.target_path or "",
                payload["content"],
                plan.base["version"],
                author=record.actor_agent_id,
            )
        except StoreError as err:
            if err.code in {"version_conflict", "not_found", "file_exists"}:
                msg = "the file changed"
                raise _stale(msg) from err
            raise
        version = result.get("version")
        return result, store_id, version if isinstance(version, int) else None

    # --------------------------------------------------------- settings

    async def plan_settings(self, changes: Mapping[str, Any]) -> ChangePlan:
        """A settings change. The validation of ``PATCH api/settings`` runs."""
        try:
            patch = parse_patch(dict(changes))
            check_skill_names(self._settings.shared_skills, patch.changes())
        except SettingsPatchError as err:
            parts = [
                f"{'.'.join(str(p) for p in item['loc']) or 'settings'}: {item['msg']}"
                for item in err.details[:8]
            ]
            msg = "the settings are not valid: " + "; ".join(parts)
            raise StoreError("settings_invalid", msg) from err
        values = patch.changes()
        service = self._settings.service()
        before = {name: service.stored(name) for name in sorted(values)}
        changes_list = [
            change
            for name in sorted(values)
            for change in field_changes(
                {name: before[name]} if before[name] is not None else None,
                {name: values[name]} if values[name] is not None else None,
            )
        ]
        return _plan(
            "settings.change",
            "settings",
            None,
            payload=values,
            base=before,
            changes=changes_list,
            target={},
        )

    async def _apply_settings(
        self, plan: ChangePlan, record: ChangeRecord
    ) -> tuple[dict[str, Any], int | None]:
        values: dict[str, Any] = plan.payload
        try:
            # The service compares the base values under its lock, and
            # returns the ID of its own history row.
            entry_id = await apply_settings_change(
                self._settings,
                values,
                Actor("agent", record.actor_agent_id),
                expected=plan.base,
            )
        except SettingsConflictError as err:
            raise _stale(str(err)) from err
        except SettingsPersonOnlyError as err:
            raise StoreError("person_only_setting", str(err)) from err
        except SettingsPatchError as err:
            # A skill that went away after the plan (TASK-230).
            raise StoreError("settings_invalid", str(err)) from err
        except SettingsModelUnknownError as err:
            raise StoreError(err.code, str(err)) from err
        return {"changed": sorted(values)}, entry_id

    # ------------------------------------------------------------ apply

    async def apply(self, plan: ChangePlan, record: ChangeRecord) -> dict[str, Any]:
        """Make the change of the plan, then record it."""
        entry_id: int | None = None
        version: int | None = None
        target_id = plan.target_id
        if plan.target_kind == "agent":
            result, target_id, version = await self._apply_agent(plan)
        elif plan.target_kind in {"rule", "trigger", "schedule", "subscription"}:
            # A rule change records a pipeline version of the owner, with
            # the calling agent as the author (task-51.1).
            with authored(f"agent:{record.actor_agent_id}"):
                result, target_id, version = await self._apply_item(plan)
        elif plan.target_kind in {"store", "file"}:
            result, target_id, version = await self._apply_knowledge(plan, record)
        else:
            result, entry_id = await self._apply_settings(plan, record)
        change_id = await self._record(plan, record, target_id, version, entry_id)
        return {
            "action": plan.action,
            "target": {**plan.diff["target"], "id": target_id},
            "change_id": change_id,
            "result": result,
        }

    async def _record(
        self,
        plan: ChangePlan,
        record: ChangeRecord,
        target_id: str | None,
        version: int | None,
        entry_id: int | None,
    ) -> int | None:
        db = self._db
        if db is None:
            return None
        values = (
            _now(),
            record.actor_agent_id,
            record.invocation_id,
            record.tool,
            plan.action,
            plan.target_kind,
            target_id,
            plan.target_path,
            version,
            entry_id,
        )

        def run(conn: Any) -> int | None:
            cur = conn.execute(
                "INSERT INTO manage_changes (changed_at, actor_agent_id, "
                "invocation_id, tool, action, target_kind, target_id, target_path, "
                "target_version, settings_entry_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            return int(cur.lastrowid) if cur.lastrowid is not None else None

        try:
            return await db.run(run)
        except Exception:
            # The change is done. A failed record must not make the agent
            # think that it failed, or the agent can repeat it.
            _LOG.exception("cannot record the manage change %s", plan.action)
            return None


def _agent_result(agent: Agent) -> dict[str, Any]:
    return {
        "id": agent.id,
        "name": agent.name,
        "version": agent.version,
        "enabled": agent.enabled,
    }


def _item_id(data: Mapping[str, Any]) -> str | None:
    value = data.get("id", data.get("item_id"))
    return value if isinstance(value, str) else None


def _item_version(data: Mapping[str, Any]) -> int | None:
    value = data.get("version")
    return value if isinstance(value, int) else None
