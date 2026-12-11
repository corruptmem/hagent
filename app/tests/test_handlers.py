"""Handler types and model tools (task-51.3, ADR 2026-11-22).

The tests start the app with ``default_components`` and FakeHA. A Pydantic
AI ``FunctionModel`` behind a real ``Meter`` replaces every chat model, and
a fake decision client replaces the decision endpoints. No test calls a
provider or a live HA instance. They prove:

- a model-call handler answers or declines with its own model, its
  instructions and its tools, and its model calls count towards the agent
  budget and appear in the trace;
- a decision-model handler uses its own allowed decision model;
- a handler that fails or declines passes the invocation on, and a model
  outside the core never gets a call;
- ``self.change_pipeline`` applies all changes as one version, or none;
- ``self.ask_model`` and ``self.decide`` call allowed models and count cost;
- backtests and shadow runs work for the model-call and decision-model
  handler types, and never write;
- an agent with a 15-minute schedule rebuilds a 6-hourly review on a
  stronger model, and the review changes the pipeline.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentsComponent, AgentService
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.config import DATABASE_FILE, Config
from hagent_app.pipeline.backtest import BacktestComponent
from hagent_app.pipeline.handover import NOTICE_KEY
from hagent_app.pipeline.models import (
    MAX_TOOL_RESULT_CHARS,
    ModelAccess,
    cut_tool_result,
)
from hagent_app.pipeline.rules import RulesComponent
from hagent_app.pipeline.turns import TurnsComponent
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
from hagent_app.router import InvocationRequest, InvocationResult, RouterComponent
from hagent_app.scheduler import SchedulerComponent
from hagent_app.skills.component import SkillsComponent
from hagent_app.storage import migrate
from hagent_app.tools import ToolContext, ToolResult, ToolsComponent
from hagent_app.tools.store_tools import SPEC_CHECKS
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.fixed import apply_fixed, pop_fixed
from helpers.home import populate
from helpers.wait import HANG_SECONDS, check_step_budget, wait_until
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

FALLBACK = {"provider": "openai", "model": "gpt-5-mini"}
STRONG = {"provider": "openai", "model": "gpt-strong"}
DECIDER = {"provider": "openai", "model": "gpt-6-luna"}
PRICES = {
    "openai:gpt-5-mini": {"input": 0.25, "output": 2.0},
    "openai:gpt-strong": {"input": 5.0, "output": 20.0},
    "openrouter:x/review": {"input": 3.0, "output": 15.0},
}
# The prices of the providers component: they make each test model known
# to the app (TASK-157). The decision model needs no meter here.
KNOWN_PRICES = {**PRICES, "openai:gpt-6-luna": {"input": 0.1, "output": 0.4}}
FALLBACK_ANSWER = "fallback answer"
REVIEW_MATCH = "{{ source == 'schedule' and data.schedule.note == 'deep review' }}"
QUARTER_MATCH = "{{ source == 'schedule' and 'note' not in data.schedule }}"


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
    router: RouterComponent
    backtest: BacktestComponent
    scheduler: SchedulerComponent
    scripts: dict[str, Script]
    decisions: FakeDecisions
    meter: Meter | None = None
    skills: SkillsComponent | None = None
    # The installation setting allowed_models that the providers component
    # reads. A test may change it in place.
    allowed: list[str] = field(default_factory=list)

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("tools__self", True)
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

    async def ok(self, agent: Agent, tool: str, args: dict[str, Any]) -> Any:
        result = await self.call(agent, tool, args)
        assert result.ok, (tool, result.error_code, result.error)
        return result.data

    async def add_stale_handler(self, agent: Agent, spec: dict[str, Any]) -> str:
        """Add an active handler with no known-model check at the write: a
        model that left the catalogue after the write (TASK-157)."""
        models = self.tools.models
        assert isinstance(models, ModelAccess)
        known, models.known = models.known, None
        try:
            return await self.add_handler(agent, spec)
        finally:
            models.known = known

    async def add_handler(
        self, agent: Agent, spec: dict[str, Any], state: str = "active"
    ) -> str:
        added = await self.ok(
            agent,
            "self.change_pipeline",
            {"changes": [{"op": "add", "spec": spec}], "reason": "test handler"},
        )
        handler_id = str(added["results"][0]["id"])
        await self.ok(
            agent,
            "self.change_pipeline",
            {
                "changes": [
                    {"op": "set_state", "handler_id": handler_id, "state": state}
                ],
                "reason": f"handler to {state}",
            },
        )
        return handler_id

    async def invoke(self, agent: Agent, text: str = "hi") -> InvocationResult:
        return await self.router.invoke(
            InvocationRequest(agent.id, "invoke", text=text)
        )

    async def rows(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]

        found: list[dict[str, Any]] = await self.db.run(run)
        return found


def _component[T](components: list[Any], cls: type[T]) -> T:
    return next(c for c in components if isinstance(c, cls))


@pytest.fixture
async def env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    async with app_env(fake_ha, tmp_path) as value:
        yield value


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
    # of the pipeline harness.
    kind = "pipeline"

    def decision_models(self, base: Any = None) -> list[Any]:
        return list(self._settings.harness("pipeline").decision_models(base))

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

    turns = _component(components, TurnsComponent)
    turns._model_for = model_for
    rules = _component(components, RulesComponent)
    rules.models.model_for = model_for
    decisions = FakeDecisions()
    app = App(config, components)
    ctx = await app.start()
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
    allowed = list(providers._settings.harness("pipeline").allowed_models())
    providers._settings = _AllowedModels(providers._settings, allowed)  # type: ignore[assignment]
    try:
        yield Env(
            _component(components, ToolsComponent),
            _component(components, AgentsComponent).service(),
            ctx.db,
            _component(components, RouterComponent),
            _component(components, BacktestComponent),
            _component(components, SchedulerComponent),
            scripts,
            decisions,
            holder["meter"],
            _component(components, SkillsComponent),
            allowed,
        )
    finally:
        await app.stop()


def _model_spec(**action: Any) -> dict[str, Any]:
    spec_action: dict[str, Any] = {
        "type": "model",
        "model": STRONG,
        "instructions": "Answer questions about the heating.",
    }
    spec_action.update(action)
    return {
        "name": "strong handler",
        "match": "{{ source == 'invoke' }}",
        "action": spec_action,
    }


# ------------------------------------------------------------ live handlers


async def test_a_model_call_handler_answers_with_its_own_model_and_tools(
    env: Env,
) -> None:
    agent = await env.agent()
    handler = await env.add_handler(
        agent,
        _model_spec(
            tools=["self.get_pipeline"],
            include={"inputs": False, "data": ["text"], "context": False},
        ),
    )
    strong = env.scripts[STRONG["model"]]
    strong.tool = ("self__get_pipeline", {})

    result = await env.invoke(agent, "is it warm?")

    assert result.status == "ok"
    assert result.path == "rule"
    assert result.result == "strong answer"
    assert result.rule_id == handler
    # The model saw only its own tool, its instructions and the data.
    assert strong.seen_tools == [["self__get_pipeline"]]
    assert "Answer questions about the heating." in strong.instructions[0]
    assert "is it warm?" in strong.prompts[0]
    assert env.scripts[FALLBACK["model"]].runs == 0
    # The chain names the handler type and the turn row of the model call.
    [step] = list(result.handler_chain)
    assert step["type"] == "model"
    assert step["outcome"] == "answered"
    turn_id = step["turn_id"]
    [turn] = await env.rows("SELECT * FROM turns WHERE id = ?", turn_id)
    assert turn["invocation_id"] == result.invocation_id
    assert json.loads(turn["input"])["handler"]["model"] == "openai/gpt-strong"
    assert turn["stop_reason"] == "answered"
    [call] = await env.rows(
        "SELECT tool, ok FROM turn_tool_calls WHERE turn_id = ?", turn_id
    )
    assert call == {"tool": "self.get_pipeline", "ok": 1}
    # Each model call counts towards the agent budget, with the invocation.
    calls = await env.rows(
        "SELECT agent_id, model, purpose, invocation_id, cost_pusd"
        " FROM provider_calls ORDER BY id"
    )
    assert [c["model"] for c in calls] == ["gpt-strong", "gpt-strong"]
    assert {c["purpose"] for c in calls} == {"handler"}
    assert {c["agent_id"] for c in calls} == {agent.id}
    assert {c["invocation_id"] for c in calls} == {result.invocation_id}
    assert all(c["cost_pusd"] > 0 for c in calls)
    # The rule statistics hold the cost of the handler.
    [stats] = await env.rows(
        "SELECT answered, cost_pusd FROM rule_stats WHERE rule_id = ?", handler
    )
    assert stats["answered"] == 1
    assert stats["cost_pusd"] == sum(c["cost_pusd"] for c in calls)
    # The pipeline view names the handler type and its model.
    pipeline = await env.ok(agent, "self.get_pipeline", {})
    assert pipeline["handlers"] == [
        {
            "id": handler,
            "type": "model",
            "name": "strong handler",
            "version": 1,
            "state": "active",
            "model": STRONG,
        }
    ]


async def test_a_model_handler_reads_a_list_of_states_in_one_call(env: Env) -> None:
    """Task-53: a handler gets the list form of ``ha.get_state`` through the
    executor, with the scope check of each ID."""
    agent = await env.agent(
        tools__ha={
            "level": "read",
            "scope": {"entities": ["light.hall", "switch.kettle"]},
        },
    )
    await env.add_handler(agent, _model_spec(tools=["ha.get_state"]))
    strong = env.scripts[STRONG["model"]]
    returns: list[Any] = []
    respond = strong.respond

    def recording(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        if isinstance(last, ModelRequest):
            returns.extend(
                p.content for p in last.parts if isinstance(p, ToolReturnPart)
            )
        return respond(messages, info)

    strong.respond = recording  # type: ignore[method-assign]
    strong.tool = ("ha__get_state", {"entity_id": ["switch.kettle", "light.hall"]})
    result = await env.invoke(agent, "which are on?")
    assert result.status == "ok"
    assert result.result == "strong answer"
    [content] = returns
    reply = json.loads(content)
    assert reply["ok"] is True
    assert [s["entity_id"] for s in reply["data"]["states"]] == [
        "switch.kettle",
        "light.hall",
    ]
    # One ID outside the scope: the handler gets the error, and no state.
    returns.clear()
    strong.tool = ("ha__get_state", {"entity_id": ["light.hall", "lock.front"]})
    await env.invoke(agent, "and the lock?")
    [content] = returns
    reply = json.loads(content)
    assert reply["ok"] is False
    assert "out_of_scope" in content
    assert "lock.front" in content
    assert '"states"' not in content


def test_a_cut_states_result_keeps_whole_items_and_valid_json() -> None:
    """Task-53: a handler model gets whole states and the count of the rest."""
    states = [{"entity_id": f"sensor.s{n}", "state": "x" * 300} for n in range(100)]
    data = {"ok": True, "data": {"states": states}}
    text = json.dumps(data, ensure_ascii=False)
    assert len(text) > MAX_TOOL_RESULT_CHARS
    cut = json.loads(cut_tool_result(data, text))
    kept = cut["data"]["states"]
    assert 0 < len(kept) < len(states)
    assert kept == states[: len(kept)]
    assert cut["data"]["truncated"] == len(states) - len(kept)
    assert len(cut_tool_result(data, text)) <= MAX_TOOL_RESULT_CHARS
    # Any other result is cut at the limit, as before.
    other = {"ok": True, "data": {"rows": states}}
    other_text = json.dumps(other)
    assert cut_tool_result(other, other_text) == (
        other_text[:MAX_TOOL_RESULT_CHARS] + " [result cut]"
    )


async def test_a_handler_gets_a_large_states_list_as_valid_json(
    env: Env, fake_ha: FakeHA
) -> None:
    ids = [f"sensor.big_{n:02d}" for n in range(50)]
    for entity_id in ids:
        await fake_ha.set_state(entity_id, "1", {"note": "n" * 600})
    tools = env.tools.executor().env
    await wait_until(lambda: all(tools.states.get(e) is not None for e in ids))
    agent = await env.agent(
        tools__ha={"level": "read", "scope": {"all": True}},
    )
    await env.add_handler(agent, _model_spec(tools=["ha.get_state"]))
    strong = env.scripts[STRONG["model"]]
    returns: list[Any] = []
    respond = strong.respond

    def recording(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        if isinstance(last, ModelRequest):
            returns.extend(
                p.content for p in last.parts if isinstance(p, ToolReturnPart)
            )
        return respond(messages, info)

    strong.respond = recording  # type: ignore[method-assign]
    strong.tool = ("ha__get_state", {"entity_id": ids})
    result = await env.invoke(agent, "read them all")
    assert result.status == "ok"
    [content] = returns
    assert len(content) <= MAX_TOOL_RESULT_CHARS
    reply = json.loads(content)
    kept = reply["data"]["states"]
    assert [s["entity_id"] for s in kept] == ids[: len(kept)]
    assert reply["data"]["truncated"] == len(ids) - len(kept) > 0


async def test_a_handler_that_declines_or_fails_passes_on_to_the_fallback(
    env: Env,
) -> None:
    agent = await env.agent()
    handler = await env.add_handler(agent, _model_spec())
    strong = env.scripts[STRONG["model"]]
    strong.final = ("decline", {"reason": "not about the heating"})

    declined = await env.invoke(agent)
    assert declined.path == "agent_turn"
    assert declined.result == FALLBACK_ANSWER
    [step] = list(declined.handler_chain)
    assert step["outcome"] == "declined"
    assert step["reason"] == "model: not about the heating"
    assert step["type"] == "model"
    # The fallback receives the reason.
    assert "not about the heating" in env.scripts[FALLBACK["model"]].prompts[-1]

    # The operator takes the model out of allowed_models (TASK-157). The
    # handler fails, and the stronger model never gets a call.
    env.allowed[:] = ["openai/gpt-5-mini"]
    runs = strong.runs
    failed = await env.invoke(agent)
    assert failed.path == "agent_turn"
    [step] = list(failed.handler_chain)
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("model_not_allowed:")
    assert strong.runs == runs
    calls = await env.rows(
        "SELECT COUNT(*) AS n FROM provider_calls WHERE invocation_id = ?"
        " AND model = 'gpt-strong'",
        failed.invocation_id,
    )
    assert calls == [{"n": 0}]
    [stats] = await env.rows(
        "SELECT declined, errors FROM rule_stats WHERE rule_id = ?", handler
    )
    assert stats == {"declined": 1, "errors": 1}


async def test_a_handler_loads_its_skills_as_guidance(env: Env) -> None:
    assert env.skills is not None
    library = env.skills.library()
    await library.create(
        "---\nname: heating-faq\ndescription: Heating answers.\n---\n"
        "Answer in degrees Celsius.\n"
    )
    agent = await env.agent()
    await env.add_handler(agent, _model_spec(skills=[{"name": "heating-faq"}]))
    strong = env.scripts[STRONG["model"]]
    result = await env.invoke(agent)
    assert result.path == "rule"
    assert "Answer in degrees Celsius." in strong.instructions[-1]
    assert "## Skill heating-faq (version 1)" in strong.instructions[-1]
    # A skill that the agent cannot see is refused when the handler is
    # written.
    refused = await env.call(
        agent,
        "self.change_pipeline",
        {
            "changes": [
                {"op": "add", "spec": _model_spec(skills=[{"name": "missing"}])}
            ],
            "reason": "r",
        },
    )
    assert refused.error_code == "skill_not_found"


async def test_a_handler_fails_when_the_core_turns_its_tool_off(env: Env) -> None:
    agent = await env.agent(tools__skill=True)
    await env.add_handler(agent, _model_spec(tools=["skill.list"]))
    current = await env.agents.get(agent.id)
    data = current.definition.to_data()
    data["tools"]["skill"] = False
    await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    runs = env.scripts[STRONG["model"]].runs

    result = await env.invoke(agent)

    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("tool_off:")
    assert env.scripts[STRONG["model"]].runs == runs


async def test_a_structured_result_must_match_the_result_schema(env: Env) -> None:
    schema = {
        "type": "object",
        "properties": {"warm": {"type": "boolean"}},
        "required": ["warm"],
    }
    agent = await env.agent(result={"type": "structured", "schema": schema})
    await env.add_handler(agent, _model_spec())
    strong = env.scripts[STRONG["model"]]
    strong.final = ("answer", {"result": {"warm": True}})
    result = await env.invoke(agent)
    assert result.path == "rule"
    assert result.result == {"warm": True}
    # The schema is in the instructions of the handler model.
    assert '"warm"' in strong.instructions[-1]


async def test_a_refused_result_schema_fails_the_handler_call(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-66.8.4 re-review S1: a stored result schema that the app
    refuses fails the call with the reason. The app accepts no answer with
    no check, and the model does not run."""
    from hagent_app.agents import store  # noqa: PLC0415

    # A save refuses the schema, so the test stores it past that check, as
    # a schema from before a new rule.
    monkeypatch.setattr(store, "_check_result_schema", lambda _d: None)
    agent = await env.agent(
        result={
            "type": "structured",
            "schema": {
                "type": "object",
                "properties": {"a": {"type": "string", "pattern": "(?=a)"}},
            },
        },
    )
    await env.add_handler(agent, _model_spec())
    strong = env.scripts[STRONG["model"]]
    strong.final = ("answer", {"result": {"a": "b"}})
    runs = strong.runs
    result = await env.invoke(agent)
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("invalid_schema:"), step
    assert "look-around" in step["reason"]
    assert strong.runs == runs


async def test_the_step_budget_bounds_the_handler_result_check(env: Env) -> None:
    """TASK-66.8.4 re-review B1: the pipeline check runs on the event loop.
    A 30-level oneOf chain fails the call in under 1 s, with no retry."""
    check_step_budget()
    defs: dict[str, Any] = {
        f"d{i}": {"oneOf": [{"$ref": f"#/$defs/d{i + 1}"}] * 2} for i in range(30)
    }
    defs["d30"] = {"type": "integer"}
    schema = {
        "type": "object",
        "$defs": defs,
        "properties": {"x": {"$ref": "#/$defs/d0"}},
    }
    agent = await env.agent(result={"type": "structured", "schema": schema})
    await env.add_handler(agent, _model_spec())
    strong = env.scripts[STRONG["model"]]
    strong.final = ("answer", {"result": {"x": 1}})
    start = time.perf_counter()
    result = await env.invoke(agent)
    # Loose bound for a loaded host. Without the step budget the chain runs
    # for hours.
    assert time.perf_counter() - start < HANG_SECONDS
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("check_too_large:"), step


async def test_a_decision_handler_uses_its_own_allowed_model(env: Env) -> None:
    agent = await env.agent()
    spec = {
        "name": "warm?",
        "match": "{{ source == 'invoke' }}",
        "action": {
            "type": "decision",
            "model": DECIDER,
            "questions": [{"type": "yes_no", "name": "warm", "text": "Is it warm?"}],
        },
        "result": "{{ 'yes' if answers.warm.probability > 0.5 else 'no' }}",
    }
    # The pipeline has no decision model: the handler names its own.
    await env.add_handler(agent, spec)
    result = await env.invoke(agent)
    assert result.path == "rule"
    assert result.result == "yes"
    [request] = env.decisions.requests
    assert (request.model.provider, request.model.model) == ("openai", "gpt-6-luna")
    [step] = list(result.handler_chain)
    assert step["type"] == "decision"


@pytest.mark.parametrize(
    ("model", "allowed", "code"),
    [
        ({"provider": "openai", "model": "gpt-no-such-model"}, ["*"], "model_unknown"),
        (DECIDER, ["openrouter/*", "openai/gpt-5-mini"], "model_not_allowed"),
    ],
)
async def test_a_decision_handler_with_a_refused_model_never_calls_it(
    env: Env, model: dict[str, str], allowed: list[str], code: str
) -> None:
    """TASK-157: the decision request fails before the decision client; the
    handler fails and the fallback answers."""
    agent = await env.agent()
    spec = {
        "name": "warm?",
        "match": "{{ source == 'invoke' }}",
        "action": {
            "type": "decision",
            "model": model,
            "questions": [{"type": "yes_no", "name": "warm", "text": "Is it warm?"}],
        },
        "result": "{{ 'yes' if answers.warm.probability > 0.5 else 'no' }}",
    }
    await env.add_stale_handler(agent, spec)
    env.allowed[:] = allowed
    result = await env.invoke(agent)
    assert result.path == "agent_turn"
    assert result.result == FALLBACK_ANSWER
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert code in step["reason"]
    assert env.decisions.requests == []


async def test_list_models_reads_the_app_catalogue(env: Env) -> None:
    """TASK-157: the tool of the real app reads the catalogue of the
    providers component. It makes no model call."""
    agent = await env.agent()
    data = await env.ok(agent, "self.list_models", {"provider": "openai", "limit": 3})
    assert 0 < len(data["models"]) <= 3
    assert data["total"] >= len(data["models"])
    assert all(m["provider"] == "openai" for m in data["models"])
    assert all("allowed" in m for m in data["models"])
    assert "genai_prices" in data["sources"]
    assert await env.rows("SELECT id FROM provider_calls") == []


async def _two_handlers(env: Env, agent: Agent, **action: Any) -> tuple[str, str]:
    """A model-call handler first, then a template handler that matches all."""
    model = await env.add_handler(agent, _model_spec(**action))
    cheap = await env.add_handler(
        agent,
        {
            "name": "cheap",
            "match": "{{ true }}",
            "action": {"type": "template", "template": "cheap"},
        },
    )
    return model, cheap


async def test_a_handler_that_wrote_and_declined_stops_the_chain(env: Env) -> None:
    agent = await env.agent()
    model, cheap = await _two_handlers(env, agent, tools=["self.set_rule_state"])
    strong = env.scripts[STRONG["model"]]
    strong.tool = ("self__set_rule_state", {"rule_id": cheap, "state": "active"})
    strong.final = ("decline", {"reason": "not mine"})

    result = await env.invoke(agent)

    # The cheap handler never runs: the fallback answers, and it learns
    # which writing tool ran.
    assert result.path == "agent_turn"
    [step] = list(result.handler_chain)
    assert (step["handler_id"], step["outcome"]) == (model, "failed")
    assert "self.set_rule_state" in step["reason"]
    assert "the model declined: not mine" in step["reason"]
    assert "self.set_rule_state" in env.scripts[FALLBACK["model"]].prompts[-1]


async def test_a_handler_that_wrote_and_hit_a_limit_stops_the_chain(env: Env) -> None:
    agent = await env.agent()
    _model, cheap = await _two_handlers(
        env, agent, tools=["self.set_rule_state"], max_tool_calls=1
    )
    strong = env.scripts[STRONG["model"]]
    call = ("self__set_rule_state", {"rule_id": cheap, "state": "active"})
    # A second tool call exceeds the limit of one.
    strong.tool, strong.final = call, call

    result = await env.invoke(agent)

    assert result.path == "agent_turn"
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("limit:")
    assert "self.set_rule_state" in step["reason"]


async def _added(env: Env, agent: Agent, spec: dict[str, Any]) -> str:
    """Add a draft handler as the user."""
    from hagent_app.common.author import authored  # noqa: PLC0415

    rules = env.tools.agent_state
    assert rules is not None
    with authored("user"):
        current = await env.agents.get(agent.id)
        ctx = ToolContext(current, invocation_id="inv-1")
        checked = SPEC_CHECKS["rule"](ctx, env.tools.executor().env, spec)
        created = await rules.create(agent.id, "rule", checked)
    return str(created["id"])


async def _set_state_as_user(env: Env, agent: Agent, handler: str, state: str) -> None:
    rules = env.tools.agent_state
    assert rules is not None
    await rules.set_rule_state(agent.id, handler, state)


# ------------------------------------------------------------ tools


async def test_change_pipeline_applies_all_changes_as_one_version_or_none(
    env: Env,
) -> None:
    agent = await env.agent()
    first = await env.ok(
        agent,
        "self.change_pipeline",
        {
            "changes": [
                {"op": "add", "spec": _model_spec()},
                {
                    "op": "add",
                    "spec": {
                        "name": "cheap",
                        "match": "{{ true }}",
                        "action": {"type": "template", "template": "cheap"},
                    },
                    "position": 0,
                },
            ],
            "reason": "two handlers",
        },
    )
    model_id, cheap_id = (r["id"] for r in first["results"])
    history = (await env.ok(agent, "self.pipeline_history", {}))["versions"]
    assert history[0]["reason"] == "two handlers"
    assert history[0]["author"] == "agent"
    assert len(history) == 1
    pipeline = await env.ok(agent, "self.get_pipeline", {})
    assert [h["id"] for h in pipeline["handlers"]] == [cheap_id, model_id]
    assert [h["type"] for h in pipeline["handlers"]] == ["rule", "model"]

    second = await env.ok(
        agent,
        "self.change_pipeline",
        {
            "changes": [
                {"op": "reorder", "handler_ids": [model_id, cheap_id]},
                {"op": "set_state", "handler_id": model_id, "state": "shadow"},
                {"op": "remove", "handler_id": cheap_id},
            ],
            "reason": "keep the model handler only",
        },
    )
    assert second["version"] == 2
    assert second["changed"] is True

    # A change that fails in the store applies nothing: the first change
    # is valid, the second names the handler twice.
    third = await env.call(
        agent,
        "self.change_pipeline",
        {
            "changes": [
                {"op": "set_state", "handler_id": model_id, "state": "active"},
                {"op": "reorder", "handler_ids": [model_id, model_id]},
            ],
            "reason": "bad",
        },
    )
    assert not third.ok
    assert third.error_code == "invalid_order"
    # A handler of the agent that a change removed is no longer its own.
    gone = await env.call(
        agent,
        "self.change_pipeline",
        {"changes": [{"op": "remove", "handler_id": cheap_id}], "reason": "bad"},
    )
    assert gone.error_code == "not_owner"
    pipeline = await env.ok(agent, "self.get_pipeline", {})
    assert pipeline["version"] == 2
    assert [(h["id"], h["state"]) for h in pipeline["handlers"]] == [
        (model_id, "shadow")
    ]


async def test_ask_model_and_decide_call_allowed_models_and_count_cost(
    env: Env,
) -> None:
    agent = await env.agent()
    env.scripts[STRONG["model"]].final = None
    env.scripts[STRONG["model"]].text = "an answer from the strong model"
    answer = await env.ok(
        agent, "self.ask_model", {"model": STRONG, "question": "Why is it cold?"}
    )
    assert answer["answer"] == "an answer from the strong model"
    assert answer["model"] == "openai/gpt-strong"
    [call] = await env.rows("SELECT agent_id, model, purpose FROM provider_calls")
    assert call == {"agent_id": agent.id, "model": "gpt-strong", "purpose": "ask"}

    decided = await env.ok(
        agent,
        "self.decide",
        {
            "model": DECIDER,
            "values": {"temperature": 17},
            "questions": [{"type": "yes_no", "name": "cold", "text": "Is it cold?"}],
        },
    )
    assert decided["answers"]["cold"]["probability"] == 0.9
    [request] = env.decisions.requests
    assert request.values == {"temperature": 17}

    # A model that the app does not know, or that allowed_models refuses,
    # never gets a call (TASK-157).
    denied = await env.call(
        agent,
        "self.ask_model",
        {"model": {"provider": "openai", "model": "gpt-other"}, "question": "q"},
    )
    assert denied.error_code == "model_unknown"
    assert "gpt-other" not in env.scripts
    env.allowed[:] = ["openai/gpt-5-mini"]
    runs = env.scripts[STRONG["model"]].runs
    denied = await env.call(agent, "self.ask_model", {"model": STRONG, "question": "q"})
    assert denied.error_code == "model_not_allowed"
    assert env.scripts[STRONG["model"]].runs == runs
    denied = await env.call(
        agent,
        "self.decide",
        {
            "model": DECIDER,
            "values": {},
            "questions": [{"type": "yes_no", "name": "q", "text": "Q?"}],
        },
    )
    assert denied.error_code == "model_not_allowed"
    assert len(env.decisions.requests) == 1


async def test_a_handler_with_an_unknown_model_never_calls_it(env: Env) -> None:
    """TASK-157: the write refuses a model that the app does not know. A
    model that leaves the catalogue after the write fails at the call,
    before the provider."""
    agent = await env.agent()
    unknown = {"provider": "openai", "model": "gpt-no-such-model"}
    refused = await env.call(
        agent,
        "self.change_pipeline",
        {"changes": [{"op": "add", "spec": _model_spec(model=unknown)}], "reason": "r"},
    )
    assert (refused.ok, refused.error_code) == (False, "model_unknown")
    await env.add_stale_handler(agent, _model_spec(model=unknown))
    result = await env.invoke(agent)
    assert result.path == "agent_turn"
    [step] = list(result.handler_chain)
    assert step["outcome"] == "failed"
    assert step["reason"].startswith("model_unknown:")
    assert "gpt-no-such-model" not in env.scripts
    calls = await env.rows(
        "SELECT COUNT(*) AS n FROM provider_calls WHERE model = 'gpt-no-such-model'"
    )
    assert calls == [{"n": 0}]


# ------------------------------------------------------------ backtest, shadow


async def _past_turn(env: Env, agent: Agent) -> InvocationResult:
    result = await env.invoke(agent, "is it warm?")
    assert result.path == "agent_turn"
    return result


async def test_backtest_and_shadow_of_a_model_handler_never_write(env: Env) -> None:
    agent = await env.agent()
    await _past_turn(env, agent)
    # Every shadow run of a model-call handler is in the sample here.
    env.backtest.sample = lambda: 0.0
    added = await env.ok(
        agent,
        "self.change_pipeline",
        {
            "changes": [
                {"op": "add", "spec": _model_spec(tools=["self.change_pipeline"])}
            ],
            "reason": "draft handler",
        },
    )
    handler = str(added["results"][0]["id"])
    strong = env.scripts[STRONG["model"]]
    # The handler model tries to change the pipeline, then agrees with the
    # fallback.
    strong.tool = (
        "self__change_pipeline",
        {"changes": [{"op": "remove", "handler_id": handler}], "reason": "x"},
    )
    strong.final = ("answer", {"result": FALLBACK_ANSWER})

    skipped = await env.ok(
        agent, "self.backtest_rule", {"rule_id": handler, "live": False}
    )
    assert skipped["coverage"]["matched"] == 1
    assert skipped["notable_cases"][0]["outcome"] == "skipped"
    assert strong.runs == 0

    result = await env.ok(agent, "self.backtest_rule", {"rule_id": handler})
    assert result["agreed"] == 1
    assert result["cost_usd"] > 0
    assert strong.runs == 1
    # The tool call of the handler was a dry run: the pipeline is the same.
    pipeline = await env.ok(agent, "self.get_pipeline", {})
    assert [h["id"] for h in pipeline["handlers"]] == [handler]
    assert pipeline["version"] == 1

    await env.ok(
        agent,
        "self.change_pipeline",
        {
            "changes": [{"op": "set_state", "handler_id": handler, "state": "shadow"}],
            "reason": "shadow",
        },
    )
    live = await _past_turn(env, agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    [run] = await env.rows(
        "SELECT status, invocation_id, cost_pusd FROM rule_shadow_runs"
        " WHERE rule_id = ?",
        handler,
    )
    assert run["status"] == "agreed"
    assert run["invocation_id"] == live.invocation_id
    assert run["cost_pusd"] > 0
    pipeline = await env.ok(agent, "self.get_pipeline", {})
    assert pipeline["version"] == 2
    assert [h["state"] for h in pipeline["handlers"]] == ["shadow"]


async def test_backtest_and_shadow_of_a_decision_handler_with_its_own_model(
    env: Env,
) -> None:
    agent = await env.agent()
    await _past_turn(env, agent)
    spec = {
        "name": "warm?",
        "match": "{{ source == 'invoke' }}",
        "action": {
            "type": "decision",
            "model": DECIDER,
            "questions": [{"type": "yes_no", "name": "warm", "text": "Is it warm?"}],
        },
        "result": "{{ 'fallback answer' if answers.warm.probability > 0.5 else 'no' }}",
    }
    added = await env.ok(
        agent,
        "self.change_pipeline",
        {"changes": [{"op": "add", "spec": spec}], "reason": "decision"},
    )
    handler = str(added["results"][0]["id"])
    result = await env.ok(agent, "self.backtest_rule", {"rule_id": handler})
    assert result["agreed"] == 1
    assert env.decisions.requests[-1].model.model == "gpt-6-luna"
    await env.ok(
        agent,
        "self.change_pipeline",
        {
            "changes": [{"op": "set_state", "handler_id": handler, "state": "shadow"}],
            "reason": "shadow",
        },
    )
    await _past_turn(env, agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    [run] = await env.rows(
        "SELECT status FROM rule_shadow_runs WHERE rule_id = ?", handler
    )
    assert run["status"] == "agreed"


async def test_a_model_handler_backtest_samples_few_cases_within_the_budget(
    env: Env,
) -> None:
    agent = await env.agent()
    for _ in range(3):
        await _past_turn(env, agent)
    added = await env.ok(
        agent,
        "self.change_pipeline",
        {"changes": [{"op": "add", "spec": _model_spec()}], "reason": "draft"},
    )
    handler = str(added["results"][0]["id"])
    strong = env.scripts[STRONG["model"]]
    strong.final = ("answer", {"result": FALLBACK_ANSWER})

    result = await env.ok(agent, "self.backtest_rule", {"rule_id": handler, "limit": 2})
    assert (result["sampled"], result["case_limit"]) == (2, 2)
    assert strong.runs == 2
    # A limit above the hard maximum is cut to it.
    capped = await env.ok(
        agent, "self.backtest_rule", {"rule_id": handler, "limit": 1000}
    )
    assert capped["case_limit"] == env.backtest.config.max_model_cases
    assert capped["sampled"] == 3

    # A budget that cannot pay the cases refuses before any model call.
    current = await env.agents.get(agent.id)
    data = current.definition.to_data()
    data["budget"]["daily_usd"] = 0.0001
    await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    runs = strong.runs
    refused = await env.call(agent, "self.backtest_rule", {"rule_id": handler})
    assert refused.error_code == "budget_too_low"
    assert strong.runs == runs


async def test_model_handler_shadow_runs_use_the_trial_sample_rate(env: Env) -> None:
    agent = await env.agent()
    spec = _model_spec()
    spec["trial"] = {"rate": 0.5}
    handler = await env.add_handler(agent, spec, state="shadow")
    strong = env.scripts[STRONG["model"]]
    strong.final = ("answer", {"result": FALLBACK_ANSWER})
    env.backtest.sample = lambda: 0.6  # outside the sample: no run
    await _past_turn(env, agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    assert strong.runs == 0
    env.backtest.sample = lambda: 0.4  # inside the sample
    await _past_turn(env, agent)
    await wait_until(lambda: not env.backtest.shadows.tasks)
    assert strong.runs == 1
    rows = await env.rows(
        "SELECT status FROM rule_shadow_runs WHERE rule_id = ?", handler
    )
    assert rows == [{"status": "agreed"}]


# ------------------------------------------------------------ the review loop


async def _finished(
    env: Env, agent: Agent, count: int, source: str = "schedule"
) -> list[dict[str, Any]]:
    """Wait until ``count`` invocations of the agent from ``source`` ended."""
    for _ in range(200):
        rows = await env.rows(
            "SELECT id, source, path, status, handler_chain FROM invocations"
            " WHERE agent_id = ? AND source = ?"
            " AND status NOT IN ('queued', 'running') ORDER BY created_at",
            agent.id,
            source,
        )
        if len(rows) >= count:
            return rows
        await asyncio.sleep(0.05)
    msg = f"fewer than {count} invocations ended"
    raise AssertionError(msg)


async def test_an_agent_rebuilds_its_review_on_a_stronger_model(env: Env) -> None:
    """A 15-minute schedule and a 6-hourly review on a stronger model.

    The review is a schedule with a note and a model-call handler that
    matches it. The 15-minute invocations do not match it, so they go to
    the next handler or the fallback. The review turn changes the pipeline.
    """
    agent = await env.agent()
    quarter = await env.ok(
        agent,
        "self.create",
        {"kind": "trigger", "spec": {"type": "time", "cron": "*/15 * * * *"}},
    )
    review = await env.ok(
        agent,
        "self.create",
        {
            "kind": "trigger",
            "spec": {"type": "time", "cron": "5 */6 * * *", "note": "deep review"},
        },
    )
    handler = await env.add_handler(
        agent,
        {
            "name": "6-hourly review",
            "match": REVIEW_MATCH,
            "action": {
                "type": "model",
                "model": STRONG,
                "instructions": "Review your recent invocations and improve your "
                "pipeline. Add cheap handlers for repeated cases.",
                "tools": [
                    "memory.export_invocations",
                    "self.get_pipeline",
                    "self.change_pipeline",
                ],
                "max_tool_calls": 20,
                "timeout_seconds": 600,
            },
        },
    )
    strong = env.scripts[STRONG["model"]]
    strong.tool = (
        "self__change_pipeline",
        {
            "changes": [
                {
                    "op": "add",
                    "spec": {
                        "name": "night setback",
                        "match": QUARTER_MATCH,
                        "action": {"type": "template", "template": "setback"},
                    },
                }
            ],
            "reason": "review: add a cheap handler for the quarter-hour runs",
        },
    )
    strong.final = ("answer", {"result": "reviewed"})
    clock = {"now": datetime(2026, 11, 23, 6, 0, tzinfo=UTC)}
    env.scheduler._clock = lambda: clock["now"]
    before = (await env.ok(agent, "self.get_pipeline", {}))["version"]

    # 06:00: the quarter-hour run. The review handler does not match.
    await env.scheduler.fire(f"item:{quarter['id']}", due=clock["now"])
    # 06:05: the review run.
    clock["now"] += timedelta(minutes=5)
    await env.scheduler.fire(f"item:{review['id']}", due=clock["now"])

    done = await _finished(env, agent, 2)
    first, second = done
    assert first["path"] == "agent_turn"
    assert json.loads(first["handler_chain"])[0]["outcome"] == "no_match"
    assert second["path"] == "rule"
    [step] = json.loads(second["handler_chain"])
    assert (step["handler_id"], step["type"], step["outcome"]) == (
        handler,
        "model",
        "answered",
    )
    # The review turn changed the pipeline, as the agent.
    history = (await env.ok(agent, "self.pipeline_history", {}))["versions"]
    assert history[0]["version"] == before + 1
    assert history[0]["author"] == "agent"
    assert (
        history[0]["reason"] == "review: add a cheap handler for the quarter-hour runs"
    )
    pipeline = await env.ok(agent, "self.get_pipeline", {})
    assert [h["name"] for h in pipeline["handlers"]] == [
        "6-hourly review",
        "night setback",
    ]
    # The new handler is a draft: it waits for a backtest and shadow runs.
    assert pipeline["handlers"][1]["state"] == "draft"
    # The review used the stronger model, the quarter-hour run the fallback.
    calls = await env.rows(
        "SELECT invocation_id, model, purpose FROM provider_calls ORDER BY id"
    )
    assert {(c["invocation_id"], c["model"], c["purpose"]) for c in calls} == {
        (first["id"], "gpt-5-mini", "turn"),
        (second["id"], "gpt-strong", "handler"),
    }


# ------------------------------------------------------------ review handover


async def test_a_handler_with_all_tools_gets_every_tool_of_the_core(
    env: Env,
) -> None:
    agent = await env.agent(tools__skill=True)
    await env.add_handler(agent, _model_spec(tools=["*"]))
    await env.invoke(agent)
    seen = set(env.scripts[STRONG["model"]].seen_tools[-1])
    assert {"self__change_pipeline", "skill__list", "memory__search"} <= seen
    # Never a tool that the core turns off.
    assert not any(name.startswith(("ha__", "manage__")) for name in seen)


def _old_database(tmp_path: Path) -> None:
    """The live database before the upgrade, migrated to 1300 and later.

    One agent has a review model that differs from its chat model and a
    review prompt; one has the chat model as review model.
    """
    from test_migration_1300 import (  # noqa: PLC0415 - shared builders
        _agent,
        _db_at_1170,
        _old,
    )

    build = tmp_path / "build"
    build.mkdir()
    conn = _db_at_1170(build)
    _agent(
        conn,
        "a" * 32,
        [
            _old(
                name="Heating",
                models__review={"provider": "openrouter", "model": "x/review"},
                review__prompt="Check the heating rules.",
                tools__self=True,
            )
        ],
    )
    _agent(
        conn,
        "e" * 32,
        [
            _old(
                name="Same",
                models__review={"provider": "openai", "model": "gpt-5-mini"},
            )
        ],
    )
    migrate(conn)
    conn.commit()
    conn.close()
    (build / "db.sqlite").rename(tmp_path / DATABASE_FILE)


async def test_the_old_review_model_takes_over_its_review_schedule(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The upgrade keeps the review cadence and the review model.

    Migration 1300 makes the review schedule and drops the review model.
    At the first start, the app gives the old review model a model-call
    handler on that schedule, with the old review prompt and every tool of
    the core. A fire of the schedule then runs the review on that model.
    """
    _old_database(tmp_path)
    async with app_env(fake_ha, tmp_path) as env:
        heating = await env.agents.get("a" * 32)
        pipeline = await env.ok(heating, "self.get_pipeline", {})
        [handler] = pipeline["handlers"]
        assert handler["type"] == "model"
        assert handler["state"] == "active"
        assert handler["model"] == {"provider": "openrouter", "model": "x/review"}
        history = (await env.ok(heating, "self.pipeline_history", {}))["versions"]
        assert history[0]["author"] == "migration"
        assert "x/review" in history[0]["reason"]
        # The migrated review trigger; the wake trigger of TASK-160 is apart.
        [item] = await env.rows(
            "SELECT id, spec FROM scheduler_items WHERE agent_id = ?"
            " AND id != 'wakeup-' || agent_id",
            heating.id,
        )
        spec = json.loads(item["spec"])
        assert spec["cron"] == "0 4 * * *"
        assert (spec["type"], spec["deliver"]) == ("time", "code")
        assert "review" not in spec
        # The handler holds the old note; the rebuilt item has none.
        assert "instructions" not in spec
        [stored] = await env.rows(
            "SELECT v.spec FROM rule_versions v WHERE v.rule_id = ?", handler["id"]
        )
        action = json.loads(stored["spec"])["action"]
        assert action["instructions"] == "Check the heating rules."
        assert action["tools"] == ["*"]
        # The agent whose review model was its chat model gets no handler.
        same = await env.agents.get("e" * 32)
        assert await env.rows("SELECT id FROM rules WHERE agent_id = ?", same.id) == []
        # The notice is gone.
        assert (
            await env.rows("SELECT key FROM app_info WHERE key = ?", NOTICE_KEY) == []
        )

        review = env.scripts.setdefault("x/review", Script())
        review.final = ("answer", {"result": "reviewed"})
        env.scheduler._clock = lambda: datetime(2026, 11, 24, 4, 0, tzinfo=UTC)
        await env.scheduler.fire(f"item:{item['id']}")
        [done] = await _finished(env, heating, 1)
        assert done["path"] == "rule"
        [step] = json.loads(done["handler_chain"])
        assert (step["handler_id"], step["type"]) == (handler["id"], "model")
        assert "Check the heating rules." in review.instructions[-1]
        assert "self__change_pipeline" in review.seen_tools[-1]
        [call] = await env.rows(
            "SELECT model, purpose FROM provider_calls WHERE invocation_id = ?",
            done["id"],
        )
        assert call == {"model": "x/review", "purpose": "handler"}

        await _review_handler_ignores_other_invocations(
            env, heating, handler["id"], item["id"], stored["spec"], review
        )

    # The agent cannot change the cadence of the handed-over schedule.
    async with app_env(fake_ha, tmp_path) as env:
        heating = await env.agents.get("a" * 32)
        [item] = await env.rows(
            "SELECT id, spec FROM scheduler_items WHERE agent_id = ?"
            " AND json_extract(spec, '$.protected') = 1",
            heating.id,
        )
        denied = await env.call(
            heating,
            "self.update",
            {
                "kind": "trigger",
                "item_id": item["id"],
                "spec": {"type": "time", "cron": "*/5 * * * *"},
            },
        )
        assert denied.error_code == "protected"
        assert json.loads(item["spec"])["cron"] == "0 4 * * *"

    # A second start makes nothing new.
    async with app_env(fake_ha, tmp_path) as env:
        heating = await env.agents.get("a" * 32)
        pipeline = await env.ok(heating, "self.get_pipeline", {})
        assert len(pipeline["handlers"]) == 1


async def test_a_review_schedule_still_reaches_its_review_handler(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """A schedule with ``review: true`` before TASK-160 keeps its review
    handler through the trigger migration (20261205122555).

    The migration makes it a time trigger with code delivery and the review
    mark. A fire keeps the source ``schedule`` and carries ``data.review``,
    so a handler that matches ``data.review is defined`` answers it, and
    the fallback gets no turn.
    """
    from hagent_app.agents import store as agents_store  # noqa: PLC0415
    from helpers.agents import old_agent  # noqa: PLC0415
    from test_migration_triggers import _db_before, _item  # noqa: PLC0415

    build = tmp_path / "build"
    build.mkdir()
    conn = _db_before(build)
    old = old_agent(
        conn,
        agents_store.parse_definition(json.dumps(definition(tools__self=True))),
    )
    _item(
        conn,
        "rv1",
        old.id,
        "schedule",
        {"type": "cron", "cron": "0 */2 * * *", "review": True},
    )
    conn.commit()
    migrate(conn)
    conn.commit()
    conn.close()
    (build / "db.sqlite").rename(tmp_path / DATABASE_FILE)
    async with app_env(fake_ha, tmp_path) as env:
        agent = await env.agents.get(old.id)
        [item] = await env.rows("SELECT spec FROM scheduler_items WHERE id = 'rv1'")
        assert json.loads(item["spec"]) == {
            "type": "time",
            "cron": "0 */2 * * *",
            "deliver": "code",
            "review": True,
        }
        handler = await env.add_handler(
            agent,
            {
                "name": "review",
                "match": "{{ data.review is defined }}",
                "action": {"type": "template", "template": "reviewed"},
            },
        )
        env.scheduler._clock = lambda: datetime(2026, 12, 6, 2, 0, tzinfo=UTC)
        await env.scheduler.fire("item:rv1")
        [done] = await _finished(env, agent, 1)
        assert done["path"] == "rule"
        [step] = json.loads(done["handler_chain"])
        assert step["handler_id"] == handler
        [row] = await env.rows(
            "SELECT request FROM invocations WHERE id = ?", done["id"]
        )
        request = json.loads(row["request"])
        assert request["data"]["review"] == {"reason": "schedule"}
        assert request["caller"]["review"] == "schedule"
        assert request["data"]["trigger"]["review"] is True
        # The fallback got no turn: no invocation went to the conversation,
        # and the fallback model got no call.
        assert (
            await env.rows(
                "SELECT id FROM invocations WHERE agent_id = ? AND source = 'review'",
                agent.id,
            )
            == []
        )
        assert env.scripts[FALLBACK["model"]].instructions == []


async def _ended(env: Env, agent: Agent, source: str, count: int = 1) -> dict[str, Any]:
    """The last of ``count`` ended invocations of ``agent`` from ``source``."""
    for _ in range(200):
        rows = await env.rows(
            "SELECT id, source, path, request, handler_chain FROM invocations"
            " WHERE agent_id = ? AND source = ?"
            " AND status NOT IN ('queued', 'running') ORDER BY created_at",
            agent.id,
            source,
        )
        if len(rows) >= count:
            return rows[-1]
        await asyncio.sleep(0.05)
    raise AssertionError(source)


async def _idle(env: Env, agent: Agent) -> None:
    """Wait until ``agent`` has no queued or running invocation."""
    for _ in range(200):
        rows = await env.rows(
            "SELECT id FROM invocations WHERE agent_id = ?"
            " AND status IN ('queued', 'running')",
            agent.id,
        )
        if not rows:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(agent.id)


async def _ended_due(
    env: Env, agent: Agent, source: str, due_prefix: str
) -> dict[str, Any]:
    """The ended invocation of ``agent`` whose review is due at the prefix."""
    for _ in range(200):
        rows = await env.rows(
            "SELECT id, source, path, request, handler_chain FROM invocations"
            " WHERE agent_id = ? AND source = ?"
            " AND status NOT IN ('queued', 'running') ORDER BY created_at",
            agent.id,
            source,
        )
        for row in rows:
            data = json.loads(row["request"])["data"]
            # A conversation trigger holds its block in the review block,
            # a code delivery in data.trigger.
            review = data.get("review") or {}
            trigger = review.get("trigger") or data.get("trigger") or {}
            if str(trigger.get("due_at", "")).startswith(due_prefix):
                return row
        await asyncio.sleep(0.05)
    raise AssertionError(due_prefix)


async def test_reviews_after_the_upgrade_follow_the_convention(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """Task-59 AC3: the agents of the live database keep their reviews.

    The database comes from migration 1300 and the handover, as the live
    installation has it. Since TASK-160, a migrated schedule with
    ``review: true`` is a time trigger with code delivery and the review
    mark: it fires with the source ``schedule`` and ``data.review`` with
    the reason ``schedule``, goes through the handler chain (empty here),
    and the fallback gets the wake-up note. The
    handed-over protected schedule delivers to the code and still reaches
    its review handler (the test above). The wake trigger (the old minimum
    wake-up) skips every handler, also one that matches all, and holds the
    old review prompt as its instructions.

    The test sets a fake scheduler clock, but APScheduler uses the real
    clock. A wake-up job at a fake date in the past would fire by itself at
    any time, concurrently with the manual fires below. So the test pauses
    APScheduler and fires the jobs itself. It finds the wake-up invocation
    by its due time, not by a count.
    """
    _old_database(tmp_path)
    async with app_env(fake_ha, tmp_path) as env:
        env.scheduler._jobs.pause()
        same = await env.agents.get("e" * 32)
        assert same is not None
        [item] = await env.rows(
            "SELECT id, spec FROM scheduler_items WHERE agent_id = ?"
            " AND id != 'wakeup-' || agent_id",
            same.id,
        )
        spec = json.loads(item["spec"])
        assert (spec["deliver"], spec["review"]) == ("code", True)
        fallback = env.scripts[FALLBACK["model"]]
        env.scheduler._clock = lambda: datetime(2026, 11, 24, 4, 0, tzinfo=UTC)
        await env.scheduler.fire(f"item:{item['id']}")
        done = await _ended_due(env, same, "schedule", "2026-11-24T04:00")
        request = json.loads(done["request"])
        assert request["data"]["review"] == {"reason": "schedule"}
        assert request["caller"]["review"] == "schedule"
        assert request["data"]["trigger"]["id"] == item["id"]
        assert done["path"] == "agent_turn"
        assert done["handler_chain"] in {None, "[]"}
        assert any(
            item["id"] in p and "This is a review turn" in p for p in fallback.prompts
        )
        [call] = await env.rows(
            "SELECT purpose FROM provider_calls WHERE invocation_id = ?", done["id"]
        )
        assert call == {"purpose": "review"}

        # The wake-up of the agent with the review handler skips it, and
        # also a template handler that matches everything.
        heating = await env.agents.get("a" * 32)
        assert heating is not None
        await env.add_handler(
            heating,
            {
                "name": "all",
                "match": "{{ true }}",
                "action": {"type": "template", "template": "rule"},
            },
        )
        # The start can fire an overdue wake-up. Let it end first, so that
        # the manual fire below is not coalesced into it.
        await _idle(env, heating)
        env.scheduler._clock = lambda: datetime(2030, 1, 1, tzinfo=UTC)
        await env.scheduler.fire(f"item:wakeup-{heating.id}")
        wake = await _ended_due(env, heating, "review", "2030-01-01")
        assert json.loads(wake["request"])["data"]["review"]["reason"] == "trigger"
        assert wake["path"] == "agent_turn"
        assert wake["handler_chain"] in {None, "[]"}
        assert any(
            "2030-01-01" in p and "Check the heating rules." in p
            for p in fallback.prompts
        )


async def _review_handler_ignores_other_invocations(  # noqa: PLR0913, PLR0917
    env: Env,
    heating: Agent,
    handler_id: str,
    item_id: str,
    spec_text: str,
    review: Script,
) -> None:
    # The handler matches only its own schedule item. Another schedule
    # and a direct invocation pass it (no_match) and never call the old
    # review model.
    assert f"data.schedule.id == '{item_id}'" in spec_text
    runs = review.runs
    other = await env.ok(
        heating,
        "self.create",
        {"kind": "trigger", "spec": {"type": "time", "cron": "*/15 * * * *"}},
    )
    env.scheduler._clock = lambda: datetime(2026, 11, 24, 4, 15, tzinfo=UTC)
    await env.scheduler.fire(f"item:{other['id']}")
    _first, quarter = await _finished(env, heating, 2)
    direct = await env.invoke(heating, "is it warm?")
    for chain in (json.loads(quarter["handler_chain"]), list(direct.handler_chain)):
        [step] = chain
        assert (step["handler_id"], step["outcome"]) == (handler_id, "no_match")
    assert quarter["path"] == "agent_turn"
    assert direct.path == "agent_turn"
    assert review.runs == runs
    calls = await env.rows(
        "SELECT COUNT(*) AS n FROM provider_calls WHERE model = 'x/review'"
        " AND invocation_id IN (?, ?)",
        quarter["id"],
        direct.invocation_id,
    )
    assert calls == [{"n": 0}]


async def test_a_failed_handover_keeps_the_notice(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_database(tmp_path)

    async def fail(*_args: Any) -> list[dict[str, Any]]:
        msg = "db locked"
        raise RuntimeError(msg)

    monkeypatch.setattr("hagent_app.pipeline.component.hand_over_reviews", fail)
    async with app_env(fake_ha, tmp_path) as env:
        rows = await env.rows("SELECT key FROM app_info WHERE key = ?", NOTICE_KEY)
        assert rows == [{"key": NOTICE_KEY}]
        assert await env.rows("SELECT id FROM rules") == []
    monkeypatch.undo()
    # The next start hands it over.
    async with app_env(fake_ha, tmp_path) as env:
        assert len(await env.rows("SELECT id FROM rules")) == 1
        assert (
            await env.rows("SELECT key FROM app_info WHERE key = ?", NOTICE_KEY) == []
        )
