"""The template test of the ``self.test_template`` tool (design 10.9).

An agent tests one rule template (match, action, result or agreement)
before it changes a rule. ``TemplateTester.run`` renders the template in
the rule template sandbox (``pipeline/rules/templates.py``) and returns the rendered
value or the error. It writes nothing:

- It never calls the tool executor. It reads no HA action, history or
  knowledge store. A context item gets its value only from the record of a
  past invocation.
- It reads states through the scoped view of the agent
  (``visible_entities``). An entity outside the scope reads as
  ``unknown``, as in a live rule.

Two kinds of input:

- **Current state**: the states in the state cache now, the current values
  of the input entities, and ``now()`` at the current time.
- **Past invocation**: one recorded invocation of the agent, as a backtest
  replays it (``pipeline/backtest/evaluate.py``): the recorded input states over
  the current states, the recorded caller data and ``now()`` at the time of
  the invocation. ``agent_result`` is the recorded agent result.

Limits: the template has at most ``MAX_TEMPLATE`` characters, the render
has the time limit of the rule templates, and the returned text has at
most ``MAX_TEXT`` characters.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import ValidationError

from hagent_app.agents import Agent
from hagent_app.pipeline.backtest.evaluate import (
    MAX_SEEN_CHARS,
    PastInvocation,
    fixed_clock,
    past_states,
    sim_owner,
)
from hagent_app.pipeline.backtest.records import item_key
from hagent_app.pipeline.backtest.runner import past_invocation
from hagent_app.pipeline.rules.spec import RuleSpec, TemplateAction
from hagent_app.pipeline.rules.stage import visible_entities
from hagent_app.pipeline.rules.templates import (
    ScopedStates,
    TemplateClock,
    TemplateEngine,
    TemplateError,
    is_true,
    parse_result,
    seen_states,
)
from hagent_app.router.overlay import StateOverlay
from hagent_app.storage import Database
from hagent_app.tools.executor import ToolExecutor
from hagent_app.tools.registry import RegistrySnapshot

# The most characters of rendered text in the answer.
MAX_TEXT = 4000

# The variables that each kind of template receives (design 10.2).
KIND_VARIABLES: dict[str, frozenset[str]] = {
    "match": frozenset({"source", "inputs", "data", "context"}),
    "action": frozenset({"source", "inputs", "data", "context"}),
    "result": frozenset({"source", "inputs", "data", "context", "output", "answers"}),
    "agreement": frozenset(
        {
            "source",
            "inputs",
            "data",
            "context",
            "output",
            "answers",
            "result",
            "rule_result",
            "agent_result",
        }
    ),
}


class TemplateTestError(Exception):
    """The test cannot run. ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _bounded(value: Any, limit: int = MAX_SEEN_CHARS) -> Any:
    text = json.dumps(value, default=str, ensure_ascii=False)
    if len(text) <= limit:
        return json.loads(text)
    return {"truncated": text[:limit]}


def rule_template(spec: RuleSpec, kind: str) -> str:
    """The template of one part of a rule. Raise ``TemplateTestError``."""
    if kind == "match":
        return spec.match
    if kind == "action":
        if isinstance(spec.action, TemplateAction):
            return spec.action.template
        msg = f"the action of the rule is {spec.action.type}, not a template"
        raise TemplateTestError("no_template", msg)
    text = spec.result if kind == "result" else spec.agreement
    if text is None:
        msg = f"the rule has no {kind} template"
        raise TemplateTestError("no_template", msg)
    return text


class TemplateTester:
    """Renders one template for an agent. It writes nothing."""

    def __init__(
        self,
        db: Database,
        executor: Callable[[], ToolExecutor],
        *,
        clock: Callable[[], TemplateClock] = TemplateClock,
        render_seconds: float = 1.0,
    ) -> None:
        self._db = db
        self._executor = executor
        self._clock = clock
        self._render_seconds = render_seconds

    async def run(  # noqa: PLR0913
        self,
        agent: Agent,
        *,
        kind: str,
        template: str,
        spec: RuleSpec | None = None,
        invocation_id: str | None = None,
        variables: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Render ``template`` and return the value or the error.

        ``spec`` is the rule that the template comes from, if any: its
        context items then take their recorded values. ``variables`` set or
        replace variables of the kind (for example ``output``).
        """
        env = self._executor().env
        visible = visible_entities(agent, env.registry.last())
        past: PastInvocation | None = None
        if invocation_id is not None:
            past = await self._db.run(
                lambda c: past_invocation(c, agent.id, invocation_id)
            )
            if past is None:
                msg = "the agent has no invocation with this ID"
                raise TemplateTestError("invocation_not_found", msg)
            view = ScopedStates.build(
                StateOverlay(env.states, past_states(past)), visible
            )
            clock = fixed_clock(self._clock().tz, past.at)
            values = self._past_variables(past, spec)
            # The recorded inputs pass the current scope, like the states
            # (task-42 review N4).
            values["inputs"] = {k: v for k, v in values["inputs"].items() if visible(k)}
        else:
            view = ScopedStates.build(env.states, visible)
            clock = self._clock()
            values = self._current_variables(agent, view, env.registry.last())
        allowed = KIND_VARIABLES[kind]
        for name, value in (variables or {}).items():
            if name in allowed:
                values[name] = value
        values = {k: v for k, v in values.items() if k in allowed}
        engine = TemplateEngine(
            view, clock, self._render_seconds, owner=sim_owner(agent.id)
        )
        answer: dict[str, Any] = {
            "kind": kind,
            "invocation_id": invocation_id,
            "at": clock.now().isoformat(),
            "variables": _bounded(values),
            "states": _bounded(seen_states(view, template)),
        }
        try:
            text = await engine.render(template, values)
        except TemplateError as err:
            answer["error"] = str(err)
            return answer
        answer["text"] = text[:MAX_TEXT]
        answer["truncated"] = len(text) > MAX_TEXT
        value = parse_result(text)
        answer["value"] = _bounded(value, MAX_TEXT)
        if kind in {"match", "agreement"}:
            answer["true"] = is_true(value)
        return answer

    @staticmethod
    def _current_variables(
        agent: Agent, view: ScopedStates, reg: RegistrySnapshot | None
    ) -> dict[str, Any]:
        """The variables of a live invocation now, as the router builds them.

        The inputs are the input entities and the entities of the input
        devices (from the last registry snapshot), with their current state.
        """
        ids = list(agent.definition.inputs.entities)
        devices = agent.definition.inputs.devices
        if devices and reg is not None:
            found: set[str] = set()
            for device_id in devices:
                found |= reg.all_entities_of_device(device_id)
            ids += sorted(found - set(ids))
        inputs: dict[str, Any] = {}
        for entity_id in ids:
            state = view.get(entity_id)
            inputs[entity_id] = None if state is None else state.state
        return {"source": "test", "inputs": inputs, "data": {}, "context": {}}

    @staticmethod
    def _past_variables(past: PastInvocation, spec: RuleSpec | None) -> dict[str, Any]:
        context: dict[str, Any] = {}
        if spec is not None:
            for item in spec.context:
                key = item_key(item)
                if key in past.context:
                    context[item.name] = past.context[key]
        return {
            "source": past.source,
            "inputs": dict(past.inputs),
            "data": dict(past.data),
            "context": context,
            "agent_result": past.agent_result,
        }


def parse_spec(raw: Any) -> RuleSpec:
    """The rule spec of a stored version. Raise ``TemplateTestError``."""
    try:
        return RuleSpec.model_validate(raw)
    except ValidationError as err:
        msg = f"the rule version is not valid: {err.error_count()} errors"
        raise TemplateTestError("invalid_rule", msg) from err
