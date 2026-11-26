"""The rule spec: the strict model of one rule version (design section 10.1).

An agent writes a rule spec with ``self.create`` or ``self.update``. The
model rejects unknown keys. ``rules/checks.py`` checks the spec against the
agent's scope when the agent writes it, and the rule stage checks each part
again when the rule runs.

Spec parts:

- ``match``: a template. The rule applies when it renders true.
- ``context``: data that the runtime collects before the action runs
  (design section 10.5). Each item has a name. Templates read it as
  ``context.<name>``.
- ``action``: a ``template``, ``decision``, ``python``, ``model`` or
  ``sub_agent`` action.
  The action type sets the **handler type** (ADR 2026-11-22,
  ``handler_type``): ``template`` and ``python`` make a rule handler,
  ``decision`` a decision-model handler, and ``model`` a model-call
  handler, and ``sub_agent`` a sub-agent handler (task-51.5). Every
  handler type has the same versions, states, backtests and shadow runs.
- ``result``: a template that builds the final result. It can render
  ``decline``. Without it, the result is the action output.
- ``writes``: service calls on output entities, with data templates, and
  values of managed outputs (``output`` and a ``value`` template, task-64).
- ``cache``: the rule result cache.
- ``agreement`` and ``trial``: for backtests and trials (``hagent_app.backtest``).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

from hagent_app.agents.definition import (
    MAX_SKILL_REFS,
    DecisionModelRef,
    ModelRef,
    SkillRef,
)
from hagent_app.rules.templates import MAX_TEMPLATE

Template = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEMPLATE)]
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
EntityId = Annotated[
    str, StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$", max_length=255)
]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,100}$")]
Service = Annotated[
    str, StringConstraints(pattern=r"^[a-z0-9_]{1,100}\.[a-z0-9_]{1,100}$")
]
StoreId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=4000)]
Label = Annotated[str, StringConstraints(min_length=1, max_length=200)]
CacheSeconds = Annotated[int, Field(ge=0, le=86_400)]

MAX_CONTEXT = 10
MAX_WRITES = 10
MAX_QUESTIONS = 50


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


# ------------------------------------------------------------------ context


class HistoryItem(_Spec):
    """Long-term statistics of entities in the read scope over a window."""

    type: Literal["history"]
    name: Name
    entity_ids: Annotated[list[EntityId], Field(min_length=1, max_length=50)]
    hours: Annotated[int, Field(ge=1, le=720)] = 24
    period: Literal["5minute", "hour", "day"] = "hour"
    cache_seconds: CacheSeconds = 0


class ActionResponseItem(_Spec):
    """The response of an HA action that only returns data."""

    type: Literal["action_response"]
    name: Name
    service: Service
    target: dict[str, JsonValue] | None = None
    data: dict[str, JsonValue] | None = None
    cache_seconds: CacheSeconds = 0


class StoreFileItem(_Spec):
    """The content of a file in an attached knowledge store."""

    type: Literal["store_file"]
    name: Name
    store_id: StoreId
    path: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    section: Annotated[str, StringConstraints(max_length=255)] | None = None
    cache_seconds: CacheSeconds = 0


class InvocationHistoryItem(_Spec):
    """The agent's recent invocations from all sources (design 10.5)."""

    type: Literal["invocation_history"]
    name: Name
    limit: Annotated[int, Field(ge=1, le=50)] = 10
    cache_seconds: CacheSeconds = 0


ContextItem = Annotated[
    HistoryItem | ActionResponseItem | StoreFileItem | InvocationHistoryItem,
    Field(discriminator="type"),
]


# ------------------------------------------------------------------ actions


class TemplateAction(_Spec):
    """The action output is the rendered template (design section 10.2)."""

    type: Literal["template"]
    template: Template


class YesNoSpec(_Spec):
    """A yes/no question. The answer is the probability of yes."""

    type: Literal["yes_no"]
    name: Name
    text: Text
    yes: Label | None = None
    no: Label | None = None


class ChoiceSpec(_Spec):
    """A choice question with 2 to 255 named options."""

    type: Literal["choice"]
    name: Name
    text: Text
    options: Annotated[dict[Label, Label], Field(min_length=2, max_length=255)]


class LevelSpec(_Spec):
    """One level of a score question."""

    label: Label
    description: Annotated[str, StringConstraints(max_length=200)] = ""


class ScoreSpec(_Spec):
    """A score question with 2 to 10 ordered levels (low first)."""

    type: Literal["score"]
    name: Name
    text: Text
    levels: Annotated[list[LevelSpec], Field(min_length=2, max_length=10)]


QuestionSpec = Annotated[
    YesNoSpec | ChoiceSpec | ScoreSpec, Field(discriminator="type")
]
Selection = bool | Annotated[list[Label], Field(max_length=100)]


class Include(_Spec):
    """The values that the decision request includes.

    ``true`` includes all, ``false`` none, and a list names the input
    entity IDs, the caller data keys or the context item names.
    """

    inputs: Selection = True
    data: Selection = True
    context: Selection = True


class DecisionAction(_Spec):
    """One decision request with one or more questions (design 10.3).

    ``model`` is the decision model of this handler. It must be in the
    model allowlist of the core. Without it, the handler uses the decision
    model of the pipeline settings (``settings.decision_model``).
    """

    type: Literal["decision"]
    model: DecisionModelRef | None = None
    questions: Annotated[
        list[QuestionSpec], Field(min_length=1, max_length=MAX_QUESTIONS)
    ]
    include: Include = Include()

    @model_validator(mode="after")
    def _unique(self) -> Self:
        names = [q.name for q in self.questions]
        if len(set(names)) != len(names):
            msg = "question names must be unique"
            raise ValueError(msg)
        return self


# The most characters of a rule script (as ``sandbox.run``).
MAX_SCRIPT = 100_000
# The rule defaults of the time limits. A rule answers on the fast path of
# the router, so its default is lower than the sandbox default (60 s).
PYTHON_WALL_SECONDS = 10
PYTHON_CPU_SECONDS = 10


class PythonLimits(_Spec):
    """Limits of one rule script run (design section 10.8).

    Each value can only lower the sandbox limits of the agent. Without a
    value, ``wall_seconds`` and ``cpu_seconds`` use the rule defaults (10 s),
    and the others use the sandbox limits.
    """

    wall_seconds: Annotated[int, Field(ge=1, le=600)] | None = None
    cpu_seconds: Annotated[int, Field(ge=1, le=600)] | None = None
    memory_mb: Annotated[int, Field(ge=256, le=8192)] | None = None
    output_kb: Annotated[int, Field(ge=1, le=1024)] | None = None


class PythonAction(_Spec):
    """A Python script in the code sandbox (design section 10.8).

    The script reads one JSON document on stdin and prints one JSON
    document on stdout. That document is the action output.
    """

    type: Literal["python"]
    script: Annotated[str, StringConstraints(min_length=1, max_length=MAX_SCRIPT)]
    limits: PythonLimits | None = None

    @model_validator(mode="after")
    def _not_blank(self) -> Self:
        if not self.script.strip():
            msg = "the script is empty"
            raise ValueError(msg)
        return self


ToolName = Annotated[
    str, StringConstraints(pattern=r"^(\*|[a-z][a-z_]{0,31}\.[a-z][a-z_]{0,63})$")
]
# ``tools: ["*"]``: every tool that the core of the agent turns on, at run
# time, as the fallback gets them.
ALL_AGENT_TOOLS = "*"
MAX_HANDLER_TOOLS = 30
MAX_HANDLER_INSTRUCTIONS = 20_000


class ModelAction(_Spec):
    """A model call with its own model, instructions, skills and tools.

    This is the action of a **model-call handler** (ADR 2026-11-22). The
    model gets ``instructions`` and the ``skills`` as its system prompt,
    and the invocation values that ``include`` selects as data. It can
    call the ``tools`` that it names, through the scope check of the
    agent. It ends with an answer (the action output) or a decline with a
    reason.

    - ``model`` must be the fallback model, the summary model, or a model
      in the model allowlist of the core.
    - ``tools`` names tools that the core of the agent turns on. ``["*"]``
      gives every tool that the core turns on at run time. A handler never
      gets a tool or a scope that the agent does not have.
    - ``max_tool_calls``, ``max_tokens`` and ``timeout_seconds`` limit one
      run. The limits of the core (``budget``) apply too.
    - ``fork`` (task-58): run the handler as a fork, off the main thread of
      the agent. The handler answers the invocation at once with the fork
      ID, and the model call runs in the fork. A dry run (backtest, shadow)
      runs the handler inline and starts no fork.
    """

    type: Literal["model"]
    model: ModelRef
    instructions: Annotated[
        str, StringConstraints(min_length=1, max_length=MAX_HANDLER_INSTRUCTIONS)
    ]
    skills: Annotated[list[SkillRef], Field(max_length=MAX_SKILL_REFS)] = Field(
        default_factory=list
    )
    tools: Annotated[list[ToolName], Field(max_length=MAX_HANDLER_TOOLS)] = Field(
        default_factory=list
    )
    include: Include = Include()
    max_tool_calls: Annotated[int, Field(ge=0, le=100)] = 10
    max_tokens: Annotated[int, Field(ge=1000, le=2_000_000)] = 100_000
    timeout_seconds: Annotated[int, Field(ge=5, le=1800)] = 120
    fork: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(set(self.tools)) != len(self.tools):
            msg = "tool names must be unique"
            raise ValueError(msg)
        if "self.fork" in self.tools:
            msg = "a handler cannot have the tool self.fork; set fork: true instead"
            raise ValueError(msg)
        if ALL_AGENT_TOOLS in self.tools and len(self.tools) > 1:
            msg = '"*" (every tool of the agent) must be the only tool name'
            raise ValueError(msg)
        if not self.instructions.strip():
            msg = "the instructions are empty"
            raise ValueError(msg)
        return self


SubAgentRef = Annotated[str, StringConstraints(min_length=1, max_length=64)]


class SubAgentAction(_Spec):
    """A call to a sub-agent (task-51.5).

    This is the action of a **sub-agent handler** (ADR 2026-11-22). The
    handler sends one invocation with the source ``parent`` to the
    sub-agent and waits for its result.

    - ``sub_agent`` names a live sub-agent of the agent, by ID or name.
    - ``text`` is a template. Its output is the text of the invocation.
    - ``include`` selects the invocation values that go as data
      (``inputs``, ``data`` and ``context``).
    - ``timeout_seconds`` limits the wait. At the limit, the app cancels
      the sub-agent invocation and the handler fails.

    A result with the status ``ok`` answers. Any other status (``fallback``,
    ``error``, ``cancelled``) fails the handler, so the invocation passes
    to the next handler and at the end to the fallback.
    """

    type: Literal["sub_agent"]
    sub_agent: SubAgentRef
    text: Template | None = None
    include: Include = Include()
    timeout_seconds: Annotated[int, Field(ge=5, le=1800)] = 120


Action = Annotated[
    TemplateAction | DecisionAction | PythonAction | ModelAction | SubAgentAction,
    Field(discriminator="type"),
]

type HandlerType = Literal["rule", "decision", "model", "sub_agent"]


def handler_type(action: Any) -> HandlerType:
    """The handler type of an action (ADR 2026-11-22)."""
    if isinstance(action, DecisionAction):
        return "decision"
    if isinstance(action, ModelAction):
        return "model"
    if isinstance(action, SubAgentAction):
        return "sub_agent"
    return "rule"


def handler_type_of(raw: Any) -> HandlerType:
    """The handler type of a stored spec (JSON data). ``rule`` if unknown."""
    action = raw.get("action") if isinstance(raw, dict) else None
    kind = action.get("type") if isinstance(action, dict) else None
    if kind == "decision":
        return "decision"
    if kind == "model":
        return "model"
    if kind == "sub_agent":
        return "sub_agent"
    return "rule"


# --------------------------------------------------------- writes and more


class WriteSpec(_Spec):
    """One service call on an output entity, built from the result.

    ``service`` and ``entity_id`` are fixed. Each value in ``data`` is a
    template. It receives ``result`` and the other variables.
    """

    service: Service
    entity_id: EntityId
    data: Annotated[dict[Slug, Template], Field(max_length=20)] = Field(
        default_factory=dict
    )


class OutputWriteSpec(_Spec):
    """One value of a managed output of the agent (task-64).

    ``output`` is the key of one of the agent's own outputs. ``value`` is a
    template. It receives ``result`` and the other variables, and its
    rendered value goes through ``output.set``, with the same checks.
    """

    output: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,47}$")]
    value: Template


type AnyWrite = WriteSpec | OutputWriteSpec


class CacheSpec(_Spec):
    """The rule result cache (design section 10.1).

    ``keys`` name input entity IDs, or caller data keys as ``data.<key>``.
    The runtime returns the previous result while the values of these keys
    stay the same and the window has not passed.
    """

    seconds: Annotated[int, Field(ge=1, le=86_400)]
    keys: Annotated[list[Label], Field(max_length=20)] = Field(default_factory=list)


class TrialSpec(_Spec):
    """Trials (task-14): an agent turn on a sample of matches."""

    enabled: bool = False
    rate: Annotated[float, Field(gt=0, le=1)] = 0.2


class RuleSpec(_Spec):
    """One rule version. Unknown keys fail."""

    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    description: Annotated[str, StringConstraints(max_length=2000)] | None = None
    match: Template
    context: Annotated[list[ContextItem], Field(max_length=MAX_CONTEXT)] = Field(
        default_factory=list
    )
    action: Action
    result: Template | None = None
    writes: Annotated[list[AnyWrite], Field(max_length=MAX_WRITES)] = Field(
        default_factory=list
    )
    cache: CacheSpec | None = None
    agreement: Template | None = None
    trial: TrialSpec | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        names = [item.name for item in self.context]
        if len(set(names)) != len(names):
            msg = "context item names must be unique"
            raise ValueError(msg)
        if isinstance(self.action, ModelAction) and self.action.fork:
            # A fork handler answers at once with the fork ID (task-58):
            # the output of the model never reaches these parts.
            used = [
                name
                for name, value in (
                    ("result", self.result),
                    ("writes", self.writes),
                    ("cache", self.cache),
                )
                if value
            ]
            if used:
                msg = (
                    "a model-call handler with fork: true cannot have "
                    + ", ".join(used)
                    + "; the fork does the work with its tools"
                )
                raise ValueError(msg)
        return self

    def templates(self) -> list[tuple[str, str]]:
        """Every template of the spec, with its place, for the static check."""
        found = [("match", self.match)]
        if isinstance(self.action, TemplateAction):
            found.append(("action.template", self.action.template))
        if isinstance(self.action, SubAgentAction) and self.action.text is not None:
            found.append(("action.text", self.action.text))
        if self.result is not None:
            found.append(("result", self.result))
        for i, write in enumerate(self.writes):
            if isinstance(write, OutputWriteSpec):
                found.append((f"writes.{i}.value", write.value))
                continue
            found += [(f"writes.{i}.data.{k}", v) for k, v in write.data.items()]
        if self.agreement is not None:
            found.append(("agreement", self.agreement))
        return found

    def to_data(self) -> dict[str, Any]:
        """The JSON form that the store keeps."""
        return self.model_dump(mode="json", exclude_none=True)
