"""A test harness for the tool executor: FakeHA, the database and fake stores."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hagent_app.agents import Agent, AgentService
from hagent_app.agents.definition import AgentDefinition, DecisionModelRef
from hagent_app.agents.pipeline import PipelineSettings
from hagent_app.agents.store import get_agent
from hagent_app.ha import HAClient, StateCache
from hagent_app.http import ChangeEvents
from hagent_app.outputs import OutputsComponent
from hagent_app.peers.service import PeerService
from hagent_app.pins.component import PinsComponent
from hagent_app.pipeline import store as pipeline_store
from hagent_app.pipeline.rules.checks import PipelineRuleChecks
from hagent_app.pipeline.tools import ALL_TOOLS
from hagent_app.router.models import InvocationRequest, InvocationResult
from hagent_app.sandbox.service import (
    EffectiveLimits,
    Sandbox,
    SandboxUnavailableError,
    effective_limits,
)
from hagent_app.skills.service import SkillLibrary
from hagent_app.storage import Database, transaction
from hagent_app.subagents.service import SubAgentService
from hagent_app.tools import AuditLog, HARegistry, ToolContext, ToolExecutor, ToolResult
from hagent_app.tools.base import ToolEnv
from hagent_app.tools.manage import ManageReader
from hagent_app.tools.shadow import ShadowLog
from hagent_app.tools.stores import StateKind
from hagent_app.workspace import Workspaces

if TYPE_CHECKING:
    from hagent_app.chat.component import ChatComponent

from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.fixed import apply_fixed, pop_fixed
from helpers.home import populate
from helpers.wait import wait_until


class FakeKnowledge:
    """A knowledge store that records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.contents: dict[tuple[str, str], dict[str, Any]] = {}
        self.written: dict[tuple[str, str], str] = {}
        # The owner of each private store (``private_owner``).
        self.owners: dict[str, str] = {}
        # The agent type of each ``for_kind`` call.
        self.kinds: list[str] = []

    def for_kind(self, kind: str) -> FakeKnowledge:
        self.kinds.append(kind)
        return self

    async def describe(self, store_ids: Sequence[str]) -> list[dict[str, Any]]:
        self.calls.append(("describe", tuple(store_ids)))
        return [{"id": s, "name": s[:6]} for s in store_ids]

    async def private_owner(self, store_id: str) -> str | None:
        self.calls.append(("private_owner", store_id))
        return self.owners.get(store_id)

    async def list_items(self, store_id: str) -> list[dict[str, Any]]:
        self.calls.append(("list_items", store_id))
        return []

    async def read(
        self, store_id: str, path: str, section: str | None, *, full: bool = False
    ) -> dict[str, Any]:
        self.calls.append(("read", store_id, path))
        return dict(self.contents.get((store_id, path), {"text": ""}))

    async def search(
        self, store_ids: Sequence[str], query: str, limit: int, *, agent_id: str
    ) -> list[dict[str, Any]]:
        self.calls.append(("search", tuple(store_ids), query, agent_id))
        return []

    async def write(  # noqa: PLR0913
        self,
        store_id: str,
        path: str,
        mode: str,
        content: str,
        *,
        old_text: str | None,
        base_version: int | None,
        actor_agent_id: str,
    ) -> dict[str, Any]:
        self.calls.append(("write", store_id, path, actor_agent_id))
        self.written[store_id, path] = content
        return {"version": 1}

    async def delete_file(
        self, store_id: str, path: str, *, base_version: int | None, actor_agent_id: str
    ) -> None:
        self.calls.append(("delete_file", store_id, path, actor_agent_id))


class FakeHistory:
    """A history store that records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.owners: dict[str, str] = {}
        self.invocation_rows: list[dict[str, Any]] = []

    async def search(
        self, agent_id: str, query: str, filters: Mapping[str, Any], limit: int
    ) -> list[dict[str, Any]]:
        self.calls.append(("search", agent_id, query))
        return []

    async def turn_owner(self, turn_id: str) -> str | None:
        return self.owners.get(turn_id)

    async def read_turn(
        self, agent_id: str, turn_id: str, *, full: bool = False
    ) -> dict[str, Any] | None:
        self.calls.append(("read_turn", agent_id, turn_id, full))
        return {"turn_id": turn_id}

    async def invocations(
        self, agent_id: str, since: str, until: str | None, limit: int
    ) -> list[dict[str, Any]]:
        self.calls.append(("invocations", agent_id, since, until, limit))
        return list(self.invocation_rows)

    async def rule_owner(self, rule_id: str) -> str | None:
        return self.owners.get(rule_id)

    async def rule_stats(self, agent_id: str, rule_id: str) -> dict[str, Any]:
        self.calls.append(("rule_stats", agent_id, rule_id))
        return {"fires": 0}

    async def rule_coverage(self, agent_id: str, days: int) -> dict[str, Any]:
        self.calls.append(("rule_coverage", agent_id, days))
        return {"days": days, "invocations": 0}


class FakeAgentState:
    """A store for rules, schedules and subscriptions that records calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.owners: dict[str, str] = {}
        self.specs: list[Mapping[str, Any]] = []

    async def owner(self, kind: StateKind, item_id: str) -> str | None:
        return self.owners.get(item_id)

    async def list_items(self, agent_id: str, kind: StateKind) -> list[dict[str, Any]]:
        self.calls.append(("list_items", agent_id, kind))
        return []

    async def create(
        self,
        agent_id: str,
        kind: StateKind,
        spec: Mapping[str, Any],
        *,
        guard: Any = None,
    ) -> dict[str, Any]:
        self.calls.append(("create", agent_id, kind))
        self.specs.append(spec)
        return {"id": "new"}

    async def update(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Any = None,
    ) -> dict[str, Any]:
        self.calls.append(("update", agent_id, kind, item_id))
        return {"id": item_id}

    async def set_enabled(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        enabled: bool,
        *,
        guard: Any = None,
    ) -> None:
        self.calls.append(("set_enabled", agent_id, kind, item_id))

    async def delete(
        self, agent_id: str, kind: StateKind, item_id: str, *, guard: Any = None
    ) -> None:
        self.calls.append(("delete", agent_id, kind, item_id))

    async def reorder_rules(self, agent_id: str, rule_ids: Sequence[str]) -> list[str]:
        self.calls.append(("reorder_rules", agent_id, tuple(rule_ids)))
        return list(rule_ids)

    async def apply_changes(
        self, agent_id: str, changes: Sequence[Mapping[str, Any]], *, reason: str
    ) -> dict[str, Any]:
        self.calls.append(("apply_changes", agent_id, tuple(changes), reason))
        return {"version": 1, "changed": True, "results": []}

    async def rollback_rule(
        self, agent_id: str, rule_id: str, version: int
    ) -> dict[str, Any]:
        self.calls.append(("rollback_rule", agent_id, rule_id, version))
        return {"id": rule_id, "version": version}

    async def backtest_rule(
        self, agent: Any, rule_id: str, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        self.calls.append(("backtest_rule", agent.id, rule_id))
        return {"id": "b" * 32, "rule_id": rule_id, "cases": []}

    async def set_rule_state(
        self, agent_id: str, rule_id: str, state: Any, *, guard: Any = None
    ) -> dict[str, Any]:
        self.calls.append(("set_rule_state", agent_id, rule_id, state))
        return {"id": rule_id, "state": state}

    async def invocation_owner(self, invocation_id: str) -> str | None:
        return self.owners.get(invocation_id)

    async def test_template(
        self, agent: Any, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        self.calls.append(("test_template", agent.id, dict(options)))
        return {"text": "", "value": None}


class FakePipeline:
    """A pipeline store that records every call (task-51.1)."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def get(self, agent_id: str) -> dict[str, Any]:
        self.calls.append(("get", agent_id))
        return {"agent_id": agent_id, "version": 0, "config": {}}

    async def history(self, agent_id: str, limit: int = 100) -> list[dict[str, Any]]:
        self.calls.append(("history", agent_id, limit))
        return []

    async def version(self, agent_id: str, version: int) -> dict[str, Any]:
        self.calls.append(("version", agent_id, version))
        return {"version": version}

    async def diff(
        self, agent_id: str, from_version: int, to_version: int | None
    ) -> dict[str, Any]:
        self.calls.append(("diff", agent_id, from_version, to_version))
        return {"from": from_version, "to": to_version, "diff": {}}

    async def rollback(
        self, agent_id: str, version: int, *, reason: str, author: str
    ) -> dict[str, Any]:
        self.calls.append(("rollback", agent_id, version, author))
        return {"version": version + 1, "changed": True}

    async def set_settings(
        self,
        agent_id: str,
        changes: Mapping[str, Any],
        *,
        reason: str,
        author: str,
    ) -> dict[str, Any]:
        self.calls.append(("set_settings", agent_id, dict(changes), author))
        return {"version": 1, "changed": True, "settings": dict(changes)}


class FakeManage:
    """A manage reader that records every read and returns empty data."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def redact(self, data: Any) -> Any:
        return data

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)

        async def read(*args: Any) -> Any:
            self.calls.append((f"manage.{name}", *args))
            if name.startswith(("list_", "search_")) or name == "audit":
                return []
            return {}

        return read


class FakeSandbox:
    """A sandbox source that records every run and starts no process.

    ``available`` False makes ``require_available`` raise, as after a
    failed probe.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.available = True
        self.counts: dict[str | None, int] = {}
        # The ``uid_key`` of each scratch run (TASK-187).
        self.uid_keys: list[str | None] = []
        # The result of each scratch run (rule scripts, task-38).
        self.scratch_result: dict[str, Any] = {
            "exit_code": 0,
            "stdout": "null",
            "stderr": "",
            "limit": None,
        }

    def service(self) -> Sandbox:
        return cast("Sandbox", self)

    def limits_for(self, definition: AgentDefinition) -> EffectiveLimits:
        return effective_limits(definition, {})

    def runs_in(self, invocation_id: str | None) -> int:
        return self.counts.get(invocation_id, 0)

    def require_available(self) -> None:
        if not self.available:
            msg = "the sandbox does not work on this system: test"
            raise SandboxUnavailableError(msg)

    async def run(
        self,
        workspace: Any,
        limits: EffectiveLimits,
        language: str,
        code: str,
        *,
        invocation_id: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("sandbox.run", workspace.agent_id, language, code))
        self.counts[invocation_id] = self.counts.get(invocation_id, 0) + 1
        return {"exit_code": 0, "stdout": "", "stderr": ""}

    async def run_scratch(  # noqa: PLR0913 - the signature of Sandbox.run_scratch
        self,
        agent_id: str,
        limits: EffectiveLimits,
        language: str,
        code: str,
        *,
        stdin: bytes | None = None,
        uid_key: str | None = None,
    ) -> dict[str, Any]:
        self.require_available()
        self.uid_keys.append(uid_key)
        self.calls.append(("sandbox.run_scratch", agent_id, language, code, stdin))
        return dict(self.scratch_result)


class SpySkills:
    """The real skill library, with a record of each content read and write.

    ``resolve`` and ``visible`` are the scope lookups: they read only the
    skills in the owner chain of the agent. ``read_version`` and
    ``agent_write`` touch skill content, so ``calls`` records them.
    """

    def __init__(self, library: SkillLibrary) -> None:
        self.library = library
        self.calls: list[tuple[Any, ...]] = []

    async def visible(self, agent_id: str) -> Sequence[Any]:
        return await self.library.visible(agent_id)

    async def resolve(self, agent_id: str, name: str) -> Any | None:
        return await self.library.resolve(agent_id, name)

    async def read_version(self, skill_id: str, version: int | None) -> Any | None:
        self.calls.append(("skill.read_version", skill_id, version))
        return await self.library.read_version(skill_id, version)

    async def agent_write(  # noqa: PLR0913
        self,
        agent_id: str,
        name: str,
        description: str,
        body: str,
        files: Mapping[str, str] | None = None,
        *,
        note: str = "",
        base_version: int | None = None,
    ) -> tuple[Any, bool]:
        self.calls.append(("skill.agent_write", agent_id, name))
        return await self.library.agent_write(
            agent_id,
            name,
            description,
            body,
            files,
            note=note,
            base_version=base_version,
        )


class _DoneHandle:
    """A submitted invocation that already ended."""

    def __init__(self, result: InvocationResult) -> None:
        self.invocation_id = result.invocation_id
        self._result = result

    def done(self) -> bool:
        return True

    async def result(self) -> InvocationResult:
        return self._result


class FakeSubRouter:
    """A router for the sub-agent service: each invocation answers at once.

    ``answer`` builds the result of a request. ``rows`` holds invocation
    rows for ``get``; each submit adds one.
    """

    def __init__(self) -> None:
        self.submitted: list[tuple[InvocationRequest, Any]] = []
        self.cancelled: list[str] = []
        self.rows: dict[str, dict[str, Any]] = {}
        self.answer: Any = lambda request: {"echo": request.text}

    async def submit(
        self, request: InvocationRequest, *, parent_guard: Any = None
    ) -> _DoneHandle:
        self.submitted.append((request, parent_guard))
        invocation_id = uuid.uuid4().hex
        result = InvocationResult(
            invocation_id,
            request.agent_id,
            "ok",
            path="agent_turn",
            result=self.answer(request),
        )
        self.rows[invocation_id] = {
            "id": invocation_id,
            "agent_id": request.agent_id,
            "source": request.source,
            "status": "ok",
            "path": "agent_turn",
            "result": result.result,
            "request": json.loads(request.to_json()),
            "created_at": "2026-01-01T00:00:00+00:00",
            "finished_at": "2026-01-01T00:00:01+00:00",
            "handler_chain": [],
            "cost_pusd": 0,
        }
        return _DoneHandle(result)

    async def cancel(self, invocation_id: str) -> bool:
        self.cancelled.append(invocation_id)
        return True

    async def get(self, invocation_id: str) -> dict[str, Any] | None:
        return self.rows.get(invocation_id)


class SpySubAgents:
    """The real sub-agent service, with a record of each acting call.

    ``children`` and ``invocation_agent`` are the reads of the scope check
    in ``authorize``; they are not recorded. Every other call is.
    """

    def __init__(self, service: SubAgentService) -> None:
        self.service = service
        self.calls: list[tuple[Any, ...]] = []

    async def children(self, parent_id: str) -> list[Any]:
        return await self.service.children(parent_id)

    async def invocation_agent(self, invocation_id: str) -> str | None:
        return await self.service.invocation_agent(invocation_id)

    async def create(self, parent: Any, definition: Any) -> Any:
        self.calls.append(("sub_create", parent.id, definition.name))
        return await self.service.create(parent, definition)

    async def update(
        self, parent: Any, child: Any, definition: Any, enabled: bool | None
    ) -> Any:
        self.calls.append(("sub_update", parent.id, child.id))
        return await self.service.update(parent, child, definition, enabled)

    async def delete(self, parent: Any, child: Any, private_store: str) -> list[str]:
        self.calls.append(("sub_delete", parent.id, child.id))
        return await self.service.delete(parent, child, private_store)

    async def message(self, parent: Any, child: Any, **options: Any) -> dict[str, Any]:
        self.calls.append(("sub_message", parent.id, child.id))
        return await self.service.message(parent, child, **options)

    async def result(self, parent: Any, invocation_id: str) -> dict[str, Any]:
        self.calls.append(("sub_result", parent.id, invocation_id))
        return await self.service.result(parent, invocation_id)

    async def trace(self, parent: Any, invocation_id: str) -> dict[str, Any]:
        self.calls.append(("sub_trace", parent.id, invocation_id))
        return await self.service.trace(parent, invocation_id)


class SpyPeers:
    """The real peer service, with a record of each send (task-55).

    ``list_peers`` and ``check`` are the reads of ``authorize``; they are
    not recorded. ``send`` acts, so ``calls`` records it.
    """

    def __init__(self, service: PeerService) -> None:
        self.service = service
        self.calls: list[tuple[Any, ...]] = []

    async def list_peers(self, sender: Any) -> dict[str, Any]:
        return await self.service.list_peers(sender)

    async def check(self, sender: Any, ref: str, invocation_id: str | None) -> Any:
        return await self.service.check(sender, ref, invocation_id)

    async def send(
        self, sender: Any, ref: str, text: str, invocation_id: str | None
    ) -> dict[str, Any]:
        self.calls.append(("peer_send", sender.id, ref))
        return await self.service.send(sender, ref, text, invocation_id)


class FakeForks:
    """The ``ForkAccess`` of the router, with a record of each start (task-58).

    ``fork_room`` is the read of ``authorize``; it is not recorded.
    ``start_fork`` acts, so ``calls`` records it. ``running`` and ``limit``
    set the room.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.running = 0
        self.limit = 2

    def fork_room(self, agent_id: str) -> tuple[int, int]:
        return self.running, self.limit

    async def start_fork(
        self, agent_id: str, task: str, *, started_by: str | None
    ) -> dict[str, Any]:
        self.calls.append(("fork", agent_id, task, started_by))
        return {"fork_id": uuid.uuid4().hex, "status": "started"}


class SpyOutputs:
    """The real ``OutputsComponent`` (task-64), with a record of each write.

    ``output_specs`` is the read of ``authorize``; it is not recorded.
    ``set_values`` acts, so ``calls`` records it. ``events`` holds the
    change events, which the link turns into agent snapshots.
    """

    def __init__(self, db: Database) -> None:
        self.events = ChangeEvents()
        self.published: list[Any] = []
        self.events.subscribe(self.published.append)
        self.component = OutputsComponent(self.events)
        self.component.bind(db)
        self.calls: list[tuple[Any, ...]] = []

    async def output_specs(self, agent_id: str) -> Mapping[str, Any]:
        return await self.component.output_specs(agent_id)

    async def set_values(
        self,
        agent_id: str,
        values: Mapping[str, Any],
        *,
        context_id: str,
        invocation_id: str | None = None,
        attributes: Mapping[str, Mapping[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("set_values", agent_id, dict(values)))
        return await self.component.set_values(
            agent_id,
            values,
            context_id=context_id,
            invocation_id=invocation_id,
            attributes=attributes,
        )


@dataclass
class FakeModels:
    """A ``ModelCaller`` that records each model call (task-51.3)."""

    calls: list[tuple[Any, ...]] = field(default_factory=list)
    answers: dict[str, Any] = field(default_factory=dict)
    # The filters of each list_models call (TASK-157): no model call.
    listed: list[tuple[Any, ...]] = field(default_factory=list)
    listed_usage: list[tuple[Any, ...]] = field(default_factory=list)
    listed_sort: list[str | None] = field(default_factory=list)
    # The models ("<provider>:<model>") that the app does not know: a
    # pipeline write refuses them (model_unknown).
    unknown: set[str] = field(default_factory=set)

    def model_known(
        self,
        provider: str,
        model: str,
        *,
        decision: bool = False,
        kind: str | None = None,
    ) -> bool:
        return f"{provider}:{model}" not in self.unknown

    async def list_models(  # noqa: PLR0913 - keyword-only filters
        self,
        *,
        provider: str | None,
        text: str | None,
        reasoning: bool | None,
        limit: int,
        usage: str = "7d",
        purpose: str | None = None,
        sort: str | None = None,
    ) -> dict[str, Any]:
        self.listed.append((provider, text, reasoning, limit))
        self.listed_usage.append((usage, purpose))
        self.listed_sort.append(sort)
        return {
            "sources": {},
            "refresh_enabled": False,
            "total": 1,
            "models": [{"provider": "openai", "model": "gpt-6-luna", "allowed": True}],
        }

    async def ask(
        self,
        agent: Any,
        ref: Any,
        *,
        question: str,
        instructions: str | None,
        max_output_tokens: int,
    ) -> dict[str, Any]:
        self.calls.append(("ask", agent.id, ref.provider, ref.model, question))
        return {"model": f"{ref.provider}/{ref.model}", "answer": "fake answer"}

    async def decide(self, agent_id: str, request: Any) -> Any:
        # Imported here: the helpers load before the app in some tests.
        from hagent_app.providers.decisions import (  # noqa: PLC0415
            DecisionResult,
            YesNoAnswer,
        )
        from hagent_app.providers.prices import TokenUsage  # noqa: PLC0415

        self.calls.append(
            ("decide", agent_id, request.model.provider, request.model.model)
        )
        return DecisionResult(
            model=request.model.model,
            answers={q.name: YesNoAnswer(q.name, 0.9) for q in request.questions},
            usage=TokenUsage(input_tokens=10),
        )


class _NoChat:
    """The chat of the pins in the harness: no secrets, no sends."""

    def secrets(self) -> list[str]:
        return []


@dataclass
class Harness:
    """Everything that a tool test needs."""

    ha: FakeHA
    client: HAClient
    states: StateCache
    registry: HARegistry
    db: Database
    agents: AgentService
    audit: AuditLog
    executor: ToolExecutor
    knowledge: FakeKnowledge = field(default_factory=FakeKnowledge)
    history: FakeHistory = field(default_factory=FakeHistory)
    agent_state: FakeAgentState = field(default_factory=FakeAgentState)
    manage: FakeManage = field(default_factory=FakeManage)
    workspaces: Workspaces | None = None
    sandbox: FakeSandbox = field(default_factory=FakeSandbox)
    pipeline: FakePipeline = field(default_factory=FakePipeline)
    skills: SpySkills | None = None
    models: FakeModels = field(default_factory=FakeModels)
    sub_agents: SpySubAgents | None = None
    sub_router: FakeSubRouter | None = None
    peers: SpyPeers | None = None
    forks: FakeForks = field(default_factory=FakeForks)
    outputs: SpyOutputs | None = None
    # The real pins (TASK-158) on the database of the harness.
    pins: PinsComponent | None = None

    def workspace_files(self) -> list[str]:
        """Every file and link below the workspaces folder (all agents)."""
        if self.workspaces is None or not self.workspaces.base.exists():
            return []
        base = self.workspaces.base
        return sorted(
            str(p.relative_to(base))
            for p in base.rglob("*")
            if p.is_symlink() or not p.is_dir()
        )

    async def store(self, kind: str, name: str = "shared") -> str:
        """Create a shared store of the agent type ``kind``. Return its ID."""
        store_id = uuid.uuid4().hex
        await self.db.run(
            lambda c: c.execute(
                "INSERT INTO knowledge_stores (id, name, agent_kind, created_at) "
                "VALUES (?, ?, ?, '2026-01-01T00:00:00+00:00')",
                (store_id, name, kind),
            )
        )
        return store_id

    async def agent(self, **changes: Any) -> Agent:
        """Create an agent with a definition from ``helpers.agents``.

        ``decision_model`` puts the model into the pipeline settings
        (task-51.1), so decision rules can run.
        """
        changes.setdefault("name", f"Agent {len(await self.agents.list_agents())}")
        decision_model: Mapping[str, Any] | None = changes.pop("decision_model", None)
        fixed = pop_fixed(changes)
        data = definition(**changes)
        agent = await self.agents.create(AgentDefinition.from_json(json.dumps(data)))
        apply_fixed(agent.id, fixed)
        if decision_model is None:
            return agent
        return await set_decision_model(self.db, agent.id, decision_model)

    async def call(
        self,
        agent: Agent,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        dry_run: bool = False,
    ) -> ToolResult:
        """Run one tool call for the agent."""
        ctx = ToolContext(agent, invocation_id="inv-1", dry_run=dry_run)
        return await self.executor.execute(ctx, tool, arguments)

    def store_calls(self) -> list[tuple[Any, ...]]:
        """Every call that reached a fake store."""
        return (
            self.knowledge.calls
            + self.history.calls
            + self.agent_state.calls
            + self.manage.calls
            + self.sandbox.calls
            + self.pipeline.calls
            + (self.skills.calls if self.skills is not None else [])
            + self.models.calls
            + (self.sub_agents.calls if self.sub_agents is not None else [])
            + (self.peers.calls if self.peers is not None else [])
            + self.forks.calls
            + (self.outputs.calls if self.outputs is not None else [])
            + (
                [("sub_submit", r.agent_id) for r, _ in self.sub_router.submitted]
                if self.sub_router is not None
                else []
            )
        )

    def reset(self) -> None:
        """Forget the recorded commands and store calls."""
        self.ha.commands.clear()
        self.knowledge.calls.clear()
        self.history.calls.clear()
        self.agent_state.calls.clear()
        self.manage.calls.clear()
        self.sandbox.calls.clear()
        self.pipeline.calls.clear()
        if self.skills is not None:
            self.skills.calls.clear()
        self.models.calls.clear()
        if self.sub_agents is not None:
            self.sub_agents.calls.clear()
        if self.peers is not None:
            self.peers.calls.clear()
        self.forks.calls.clear()
        if self.outputs is not None:
            self.outputs.calls.clear()
            self.outputs.published.clear()
        if self.sub_router is not None:
            self.sub_router.submitted.clear()


async def set_decision_model(
    db: Database, agent_id: str, ref: Mapping[str, Any] | None
) -> Agent:
    """Set the decision model of the agent's pipeline. Return the agent."""
    settings = PipelineSettings(
        decision_model=None if ref is None else DecisionModelRef(**ref)
    )

    def run(conn: Any) -> Agent:
        with transaction(conn):
            pipeline_store.change_settings(
                conn, agent_id, settings, reason="test", author="user"
            )
        return get_agent(conn, agent_id)

    return await db.run(run)


@asynccontextmanager
async def harness(tmp_path: Path, **executor_options: Any) -> AsyncIterator[Harness]:
    """Start FakeHA with the sample home, the client, the cache and the registry."""
    async with FakeHA() as ha:
        populate(ha)
        client = HAClient(ha.url, ha.token, backoff_initial=0.05, backoff_max=0.1)
        states = StateCache(client)
        registry = HARegistry(client)
        await states.start()
        await registry.start()
        await client.start()
        db = await Database.open(tmp_path / "hagent.db")
        try:
            await wait_until(lambda: states.ready and not registry.stale)
            knowledge, history, agent_state, manage, sandbox, pipeline = (
                FakeKnowledge(),
                FakeHistory(),
                FakeAgentState(),
                FakeManage(),
                FakeSandbox(),
                FakePipeline(),
            )
            # A 1 MiB default quota, so that a test can pass it.
            workspaces = Workspaces(tmp_path / "workspaces", lambda: 1)
            skills = SpySkills(SkillLibrary(db))
            models = FakeModels()
            agents = AgentService(db, ChangeEvents())
            sub_service = SubAgentService()
            sub_service.bind(db, agents)
            sub_router = FakeSubRouter()
            sub_service.router = sub_router
            sub_agents = SpySubAgents(sub_service)
            peer_service = PeerService()
            peer_service.bind(db, agents.reader)
            peer_service.use_router(sub_router)
            peers = SpyPeers(peer_service)
            forks = FakeForks()
            outputs = SpyOutputs(db)
            pins = PinsComponent(cast("ChatComponent", _NoChat()))
            pins.bind(db)
            env = ToolEnv(
                ha=client,
                states=states,
                registry=registry,
                knowledge=knowledge,
                history=history,
                agent_state=agent_state,
                pipeline=pipeline,
                manage=cast("ManageReader", manage),
                workspaces=workspaces,
                sandbox=sandbox,
                skills=skills,
                models=models,
                sub_agents=sub_agents,
                peers=peers,
                forks=forks,
                rule_checks=PipelineRuleChecks(),
                outputs=outputs,
                pins=pins,
                shadow=ShadowLog(db),
                shadow_overlay=ShadowLog(db),
            )
            audit = AuditLog(db)
            executor = ToolExecutor(
                env, audit, **{"tools": ALL_TOOLS, **executor_options}
            )
            yield Harness(
                ha,
                client,
                states,
                registry,
                db,
                agents,
                audit,
                executor,
                knowledge,
                history,
                agent_state,
                manage,
                workspaces,
                sandbox,
                pipeline,
                skills,
                models,
                sub_agents,
                sub_router,
                peers,
                forks,
                outputs,
                pins,
            )
        finally:
            await registry.stop()
            await states.stop()
            await client.stop()
            await db.close()
