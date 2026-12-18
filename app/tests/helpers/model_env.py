"""The app with fake chat models and fake decisions, for the tests of the
model tools (``llm.ask``, ``llm.decide``, ``llm.list_models``).

``app_env`` starts the app with ``default_components`` and FakeHA. A
Pydantic AI ``FunctionModel`` behind a real ``Meter`` replaces every chat
model, and a fake decision client replaces the decision endpoints. No test
calls a provider or a live HA instance. TASK-255.3 moved it here from the
tests of the pipeline handlers.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hagent_app.agents import Agent, AgentsComponent, AgentService
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.providers import (
    ConfigKeySource,
    Meter,
    MeteredModel,
    PriceTable,
    ProvidersComponent,
)
from hagent_app.providers import ProvidersConfig as PConfig
from hagent_app.providers.decisions import (
    DecisionRequest,
    DecisionResult,
    YesNoAnswer,
)
from hagent_app.providers.prices import TokenUsage
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from hagent_app.tools.model_access import ModelAccess
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.fixed import apply_fixed, pop_fixed
from helpers.home import populate

FALLBACK = {"provider": "openai", "model": "gpt-5-mini"}
STRONG = {"provider": "openai", "model": "gpt-strong"}
DECIDER = {"provider": "openai", "model": "gpt-6-luna"}
PRICES = {
    "openai:gpt-5-mini": {"input": 0.25, "output": 2.0},
    "openai:gpt-strong": {"input": 5.0, "output": 20.0},
}
# The prices of the providers component: they make each test model known
# to the app (TASK-157). The decision model needs no meter here.
KNOWN_PRICES = {**PRICES, "openai:gpt-6-luna": {"input": 0.1, "output": 0.4}}
FALLBACK_ANSWER = "fallback answer"


@dataclass
class Script:
    """What the fake chat model of one model name does.

    ``tool``: a tool call (provider tool name and arguments) in the first
    response of each run. ``final``: the output tool (``answer`` or
    ``decline``) and its arguments, after the tool result. ``None`` answers
    with plain text.
    """

    tool: tuple[str, dict[str, Any]] | None = None
    final: tuple[str, dict[str, Any]] | None = None
    text: str = FALLBACK_ANSWER
    runs: int = 0
    seen_tools: list[list[str]] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)

    def respond(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        returned = isinstance(last, ModelRequest) and any(
            isinstance(p, ToolReturnPart) for p in last.parts
        )
        if not returned:
            self.runs += 1
            self.seen_tools.append([t.name for t in info.function_tools])
            self.instructions.append(info.instructions or "")
            self.prompts.append(
                " ".join(
                    str(getattr(p, "content", ""))
                    for p in last.parts
                    if isinstance(last, ModelRequest)
                )
            )
        usage = RequestUsage(input_tokens=1000, output_tokens=100)
        if not returned and self.tool is not None:
            name, args = self.tool
            return ModelResponse(parts=[ToolCallPart(name, args)], usage=usage)
        if self.final is None:
            return ModelResponse(parts=[TextPart(self.text)], usage=usage)
        name, args = self.final
        return ModelResponse(parts=[ToolCallPart(name, args)], usage=usage)


@dataclass
class FakeDecisions:
    """A decision client that records each request. ``check`` is the model
    check of the providers component, which the real client runs first."""

    requests: list[DecisionRequest] = field(default_factory=list)
    check: Callable[[str, str, str | None], None] | None = None

    async def decide(
        self, request: DecisionRequest, *, agent_id: str | None
    ) -> DecisionResult:
        if self.check is not None:
            self.check(request.model.provider, request.model.model, agent_id)
        self.requests.append(request)
        return DecisionResult(
            model=request.model.model,
            answers={q.name: YesNoAnswer(q.name, 0.9) for q in request.questions},
            usage=TokenUsage(input_tokens=10),
        )


@dataclass
class Env:
    tools: ToolsComponent
    agents: AgentService
    db: Any
    scripts: dict[str, Script]
    decisions: FakeDecisions
    meter: Meter | None = None
    # The installation setting allowed_models that the providers component
    # reads. A test may change it in place.
    allowed: list[str] = field(default_factory=list)

    async def agent(self, **changes: Any) -> Agent:
        fixed = pop_fixed(changes)
        data = definition(**changes)
        agent = await self.agents.create(AgentDefinition.from_json(json.dumps(data)))
        apply_fixed(agent.id, fixed)
        return agent

    async def call(
        self, agent: Agent, tool: str, args: dict[str, Any], *, inv: str = "inv-1"
    ) -> ToolResult:
        current = await self.agents.get(agent.id)
        ctx = ToolContext(current, invocation_id=inv)
        return await self.tools.executor().execute(ctx, tool, args)

    async def rows(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

        found: list[dict[str, Any]] = await self.db.run(run)
        return found


def _component[T](components: list[Any], cls: type[T]) -> T:
    return next(c for c in components if isinstance(c, cls))


class _AllowedModels:
    """The settings of the providers component, with a list of allowed
    models that a test can change."""

    def __init__(self, settings: Any, allowed: list[str]) -> None:
        self._settings = settings
        self._allowed = allowed

    def allowed_models(self) -> tuple[str, ...]:
        return tuple(self._allowed)

    def for_agent(self, _agent_id: str) -> _AllowedModels:
        # One test list for each harness.
        return self

    def harness(self, _kind: str) -> _AllowedModels:
        return self

    # The harness of each agent: the decision models of the real settings
    # of the code harness.
    kind = "code"

    def decision_models(self, base: Any = None) -> list[Any]:
        return list(self._settings.harness("code").decision_models(base))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._settings, name)


@asynccontextmanager
async def app_env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    """Start the app on ``tmp_path`` with fake models and decisions."""
    populate(fake_ha)
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
    )
    components = default_components()
    scripts: dict[str, Script] = {
        FALLBACK["model"]: Script(),
        STRONG["model"]: Script(final=("answer", {"result": "strong answer"})),
    }
    holder: dict[str, Any] = {}

    def model_for(
        ref: Any, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Any:
        # As ProvidersComponent.chat_model: the model check comes first.
        holder["providers"].check_allowed(ref.provider, ref.model, agent_id)
        script = scripts.setdefault(ref.model, Script())
        return MeteredModel(
            FunctionModel(script.respond, model_name=ref.model),
            holder["meter"],
            provider=ref.provider,
            agent_id=agent_id,
            max_output_tokens=200,
        )

    decisions = FakeDecisions()
    app = App(config, components)
    ctx = await app.start()
    tools = _component(components, ToolsComponent)
    assert isinstance(tools.models, ModelAccess)
    tools.models.model_for = model_for
    pconfig = PConfig(price_overrides=PRICES)
    holder["meter"] = Meter(
        ctx.db, pconfig, PriceTable(PRICES), ConfigKeySource(pconfig)
    )
    providers = _component(components, ProvidersComponent)
    providers._decisions = decisions  # type: ignore[assignment]
    decisions.check = providers.check_decision_allowed
    assert providers._prices is not None
    providers._prices.set_overrides(KNOWN_PRICES)
    holder["providers"] = providers
    assert providers._settings is not None
    allowed = list(providers._settings.harness("code").allowed_models())
    providers._settings = _AllowedModels(providers._settings, allowed)  # type: ignore[assignment]
    try:
        yield Env(
            tools,
            _component(components, AgentsComponent).service(),
            ctx.db,
            scripts,
            decisions,
            holder["meter"],
            allowed,
        )
    finally:
        await app.stop()
