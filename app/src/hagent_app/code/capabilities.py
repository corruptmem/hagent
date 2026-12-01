"""The Pydantic AI and harness capabilities of a code turn (TASK-66.19).

Design-code-first section 19 lists them. Each one is on by default, and the
operator turns each one off in ``core.toml`` (``[capabilities]``, the
definition section ``Capabilities``). ``turn_capabilities`` builds the list
for one turn from these flags.

Safety rules:

- **Tool paths.** Code mode, the sub-agents, the dynamic workflow, the
  background tools and the tool search call the tools of the turn on
  another path. These tools are the functions of ``ConversationTools`` and
  of the file tools, so each call still goes through ``ToolExecutor.
  execute``: the scope check, the approval check, shadow mode, the tool
  call count and the audit log. The helper agent of the sub-agents and of
  the dynamic workflow gets the same functions (``CapabilityParts.tools``),
  never a tool of its own.
- **Deferred calls.** ``HandleDeferredToolCalls`` refuses each deferred
  call. The approvals of hagent stay in the tool executor.
- **Model calls.** Each model call of a capability (advisor, sub-agents,
  dynamic workflow, judge, smart search, file understanding) goes to the
  summary model of the definition through the model factory, so the meter
  counts it against the daily budget of the agent. ``PurposeModel`` gives
  each one its own meter purpose (``code_<capability>``). The refine round
  and the provider compaction are requests of the chat model.
- **Provider tools.** Web search and web fetch run at the provider. The
  native tools are optional: a model that does not support one leaves it
  out, and the turn does not fail.
- **Code mode.** The harness ``CodeMode`` (Monty), not ``IPythonCodeMode``.
  ``IPythonCodeMode`` is not a sandbox: the model code would run as the app
  process, with administrator access to HA. Monty does not run the
  environment of the agent and the client library: the ``hagent`` program
  and the client library in ``run_command`` do (TASK-84).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, tzinfo
from typing import TYPE_CHECKING, Any, Literal

from pydantic_ai import Agent as ModelAgent
from pydantic_ai import Tool as ModelTool
from pydantic_ai.capabilities import (
    AbstractCapability,
    FileUnderstanding,
    HandleDeferredToolCalls,
    NativeCompaction,
    PrepareTools,
    Thinking,
    ToolSearch,
    UseThreadExecutor,
    WebFetch,
    WebSearch,
)
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.native_tools import WebFetchTool, WebSearchTool
from pydantic_ai.tools import DeferredToolResults, ToolDenied
from pydantic_ai.usage import UsageLimits
from pydantic_ai_harness.advisor import Advisor
from pydantic_ai_harness.announce_working_directory import AnnounceWorkingDirectory
from pydantic_ai_harness.background_tools import BackgroundTools
from pydantic_ai_harness.code_mode import CodeMode
from pydantic_ai_harness.current_time import CurrentTime
from pydantic_ai_harness.dynamic_workflow import DynamicWorkflow
from pydantic_ai_harness.goal import Goal, GoalVerifier
from pydantic_ai_harness.memory import Memory
from pydantic_ai_harness.planning import Planning, PlanStore, TaskStatus
from pydantic_ai_harness.refine_output import RefineOutput
from pydantic_ai_harness.report_stale_files import ReportStaleFiles
from pydantic_ai_harness.report_tool_errors import ReportToolErrors
from pydantic_ai_harness.smart_search import SmartSearch
from pydantic_ai_harness.sub_agents import SubAgent, SubAgents
from pydantic_ai_harness.tool_output_limits import (
    GREP_TOOL_NAME,
    READ_TOOL_NAME,
    Band,
    Passthrough,
    ToolOutputLimits,
    Truncate,
)
from pydantic_ai_harness.trajectory_judge import TrajectoryJudge

from hagent_app.providers.meter import current_purpose
from hagent_app.providers.retry import agent_model

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.messages import ModelMessage, ModelResponse
    from pydantic_ai.models import (
        Model,
        ModelRequestContext,
        ModelRequestParameters,
        StreamedResponse,
    )
    from pydantic_ai.settings import ModelSettings
    from pydantic_ai.tools import DeferredToolRequests, ToolDefinition
    from pydantic_ai_harness.memory import MemoryStore
    from pydantic_ai_harness.planning import PlanItem

    from hagent_app.agents.definition import Capabilities

# The effort of the ``thinking`` capability when the chat model names none.
# Pydantic AI sends ``Thinking(True)`` as ``medium`` to OpenAI and to
# OpenRouter, so this is the same request, and the meter records it.
DEFAULT_EFFORT = "medium"
# The size from which ToolOutputLimits truncates a tool result.
TOOL_RESULT_CHARS = 8_000
# The meter purposes of the model calls of the capabilities.
PURPOSE_ADVISOR = "code_advisor"
PURPOSE_SUB_AGENT = "code_sub_agent"
PURPOSE_JUDGE = "code_judge"
PURPOSE_SMART_SEARCH = "code_smart_search"
PURPOSE_FILE_UNDERSTANDING = "code_file_understanding"
PURPOSE_COMPACTION = "code_compaction"
# The most advisor calls of one turn.
ADVISOR_MAX_USES = 3
# The judge reviews the turn after each of so many model requests.
JUDGE_EVERY = 10
# The limits of one run of the helper agent (a sub-agent or a workflow
# call). Its tool calls also count toward the tool call limit of the turn.
HELPER_REQUESTS = 20
HELPER_MAX_CALLS = 5
HELPER_TIMEOUT_SECONDS = 600.0
WORKFLOW_MAX_AGENT_CALLS = 8
# The tools that can run in the background: slow, and with a result that
# the model can wait for.
BACKGROUND_TOOLS = ("run_command",)
# The tools that stay hidden until the model searches for them: rarely
# used, and each request then sends a shorter tool list.
DEFERRED_PREFIXES = ("logs__", "git__show", "git__restore")
# The memory folder in the working tree (below ``knowledge/``, the memory
# of a code agent, design-code-first 11.3).
MEMORY_FOLDER = "knowledge/memory"
# The characters of one token in the estimate of the context.
CHARS_PER_TOKEN = 4
# The threads of the synchronous tool functions of all turns.
THREADS = 4

GOAL = (
    "Handle each wake reason of the prompt. Leave the code of the agent "
    "running, and commit the work when it is done."
)
# The goal text of a turn with an active goal (TASK-80.1). The harness
# ``Goal`` adds its own unattended guidance after it. The harness ``Coder``
# autonomy guidance (``autonomy='max'``) is not reused: it is private to
# ``pydantic_ai_harness.coder._instructions``, and it is written for a
# general software agent (a workspace to clean, heredocs, `read_file`),
# which conflicts with the hagent preamble. The turn
# handles its wake reasons first, and then works on the goal. The final text
# is a progress report.
GOAL_FRAME = (
    "First handle each wake reason of the prompt. Then keep working on "
    "{owner} until it is met:\n{goal}\n{plan}"
    "The final text is then a short progress report: what you did, what you "
    "found, and what is next. Leave the code of the agent running, and commit "
    "the work when it is done."
)
# The review focus of the trajectory judge for a turn with a goal.
JUDGE_GOAL_FOCUS = (
    "The agent works on this goal:\n{goal}\n"
    "Its plan is in the latest <plan_reminder> element of the trajectory. "
    "Steer when the work drifts from the goal or from the plan, or when the "
    "plan and the work disagree: for example a step marked completed with no "
    "sign of the work, or work on a step that the plan does not have. Do not "
    "judge whether the goal is met: another check decides that."
)
# The plan part of ``GOAL_FRAME``, with and without the plan tools.
GOAL_PLAN = (
    "Keep a plan of the work for the goal with the plan tools. Mark a step "
    "completed when it is done, or cancelled with the reason when you cannot "
    "do it. Give the final text only when the plan has no open steps. "
)
GOAL_NO_PLAN = (
    "Give the final text only when the goal is met, or when you cannot go on. "
)
# The most output retries of a turn with an operator goal: each rejection of
# the goal check uses one.
GOAL_RETRIES = 3
# The retries of one tool for each agent of a turn (TASK-94): a tool that
# fails so many times in a row goes back to the model each time, and the
# next failure ends the turn. A success of the tool resets its count. The
# loop nudge (DetectLoops, three equal results) reaches the model first, and
# the count bounds a model that changes its arguments each time.
TOOL_RETRIES = 5
# The plan steps that are not done.
OPEN_STATUSES = frozenset(
    {TaskStatus.pending, TaskStatus.in_progress, TaskStatus.blocked}
)
NO_PLAN = (
    "The plan is empty. Write a plan of the work for the goal with the plan "
    "tools, and do the work. When the goal is met, mark each step completed."
)
DEFERRED_REFUSAL = (
    "This call needs an approval outside the tool executor, and a code turn "
    "has none. The tool executor applies the approval rules of the agent."
)
HELPER_INSTRUCTIONS = (
    "You are a helper of a code agent of hagent. Do the task that you get, "
    "with the tools that you have, and answer with a short report of what "
    "you found or did. The task text is from the code agent."
)

_threads: ThreadPoolExecutor | None = None


def _thread_pool() -> ThreadPoolExecutor:
    """The thread pool of the synchronous tool functions, made once."""
    global _threads  # noqa: PLW0603 - one pool for the app
    if _threads is None:
        _threads = ThreadPoolExecutor(THREADS, thread_name_prefix="hagent-code-tool")
    return _threads


class PurposeModel(WrapperModel):
    """A model whose calls have their own meter purpose. The meter reads
    ``current_purpose`` when a call starts (``providers/meter.py``)."""

    def __init__(self, wrapped: Model, purpose: str) -> None:
        super().__init__(wrapped)
        self.purpose = purpose

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        token = current_purpose.set(self.purpose)
        try:
            return await self.wrapped.request(
                messages, model_settings, model_request_parameters
            )
        finally:
            current_purpose.reset(token)

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncIterator[StreamedResponse]:
        token = current_purpose.set(self.purpose)
        try:
            async with self.wrapped.request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as stream:
                yield stream
        finally:
            current_purpose.reset(token)

    async def compact_messages(
        self, request_context: ModelRequestContext, *, instructions: str | None = None
    ) -> ModelResponse:
        token = current_purpose.set(self.purpose)
        try:
            return await self.wrapped.compact_messages(
                request_context, instructions=instructions
            )
        finally:
            current_purpose.reset(token)


class CompactionPurposeModel(WrapperModel):
    """A chat model whose provider compaction has its own meter purpose.
    Its requests keep the purpose of the turn."""

    def __init__(self, wrapped: Model, purpose: str) -> None:
        super().__init__(wrapped)
        self.purpose = purpose

    async def compact_messages(
        self, request_context: ModelRequestContext, *, instructions: str | None = None
    ) -> ModelResponse:
        token = current_purpose.set(self.purpose)
        try:
            return await self.wrapped.compact_messages(
                request_context, instructions=instructions
            )
        finally:
            current_purpose.reset(token)


def supports_native_compaction(model: Model) -> bool:
    """True when the provider of ``model`` compacts on demand (the OpenAI
    Responses API)."""
    return bool(model.profile.get("supports_compaction_on_demand", False))


def _context_tokens(request_context: ModelRequestContext) -> int:
    """The tokens of the context of a request: the input and the output of
    the newest response as the provider reported them, or an estimate (4
    characters for each token) of the history, the instructions and the
    tool definitions when that is larger. A stream that stopped early can
    report less."""
    messages = request_context.messages
    reported = 0
    for message in reversed(messages):
        usage = getattr(message, "usage", None)
        if message.kind == "response" and usage is not None:
            reported = int(usage.input_tokens) + int(usage.output_tokens)
            break
    chars = 0
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                chars += len(part.args_as_json_str())
            else:
                chars += len(str(getattr(part, "content", "")))
    last = next((m for m in reversed(messages) if m.kind == "request"), None)
    chars += len(getattr(last, "instructions", None) or "")
    for tool in request_context.model_request_parameters.function_tools:
        chars += len(tool.name) + len(tool.description or "")
        chars += len(str(tool.parameters_json_schema))
    return max(reported, chars // CHARS_PER_TOKEN)


@dataclass
class CompactAtTarget(AbstractCapability[None]):
    """Ask for a compaction when the context of the newest response is above
    ``target_tokens``. ``NativeCompaction`` then compacts at the provider.
    It replaces ``TieredCompaction`` for a model that compacts on demand."""

    target_tokens: int = 1

    async def before_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        if _context_tokens(request_context) > self.target_tokens:
            ctx.request_compaction(reason="threshold")
        return request_context


def refuse_deferred(
    _ctx: RunContext[None], requests: DeferredToolRequests
) -> DeferredToolResults:
    """Refuse each deferred call: approvals and external calls."""
    denied = ToolDenied(DEFERRED_REFUSAL)
    return DeferredToolResults(
        approvals={call.tool_call_id: denied for call in requests.approvals},
        calls={call.tool_call_id: denied for call in requests.calls},
    )


def _deferred(_ctx: RunContext[None], tool_def: Any) -> bool:
    return str(tool_def.name).startswith(DEFERRED_PREFIXES)


def thinking_effort(flags: Capabilities, effort: str | None) -> str | None:
    """The reasoning effort that the requests of a turn carry: the effort of
    the chat model, or ``DEFAULT_EFFORT`` when the ``thinking`` capability
    is on and the chat model names none. ``None``: nothing is sent."""
    if not flags.thinking:
        return effort
    return effort or DEFAULT_EFFORT


_RESULT_TOOLS = frozenset({READ_TOOL_NAME, GREP_TOOL_NAME})


def _without_result_tools(
    _ctx: RunContext[None], tool_defs: list[ToolDefinition]
) -> list[ToolDefinition]:
    return [t for t in tool_defs if t.name not in _RESULT_TOOLS]


def output_limits(
    max_chars: int = TOOL_RESULT_CHARS,
) -> list[AbstractCapability[None]]:
    """The harness ``ToolOutputLimits`` with one ``Truncate`` band, and a
    filter that hides its tools ``read_tool_result`` and
    ``grep_tool_result``. These tools read only spilled results, and a band
    that truncates spills none. So they could never return a result, and
    each request would send them for nothing."""
    bands = [Band(over=max_chars, action=Truncate(max_chars=max_chars))]
    out: list[AbstractCapability[None]] = [ToolOutputLimits(bands=bands)]
    if all(isinstance(b.action, (Truncate, Passthrough)) for b in bands):
        out.append(PrepareTools(_without_result_tools))
    return out


@dataclass(frozen=True, slots=True)
class CapabilityParts:
    """What ``turn_capabilities`` needs from the turn.

    - ``flags``: the capability flags of the definition.
    - ``effort``: the reasoning effort that the requests carry
      (``thinking_effort``), or ``None``.
    - ``side_model``: the summary model with a meter purpose. It retries
      at the model (``RetryingModel``) when the summary model does.
    - ``time_zone``: the time zone of HA.
    - ``tools``: the tools of the helper agent: the tool functions of the
      turn, each one through the tool executor.
    - ``code_tools``: the names of the tools that code mode folds into
      ``run_code``.
    - ``memory``: the memory store behind the tool executor, or ``None``
      (no file tools in the turn).
    - ``goal``: the active goal of the turn, or empty. ``goal_owner``:
      ``operator`` (``turns.goal``) or ``agent`` (``agent.toml``).
    - ``plan``: the plan store of the turn, or ``None`` (a new plan for each
      run). The runner loads it from the brain folder of the agent.
    """

    flags: Capabilities
    effort: str | None
    side_model: Callable[[str], Model]
    time_zone: tzinfo = UTC
    tools: Sequence[ModelTool[None]] = ()
    code_tools: frozenset[str] = frozenset()
    memory: MemoryStore | None = None
    goal: str = ""
    goal_owner: str = "operator"
    plan: PlanStore | None = None


GOAL_OWNERS = {
    "operator": "this goal of the operator",
    "agent": "your own goal from `agent.toml`",
}


def goal_text(goal: str, owner: str = "operator", *, planning: bool = True) -> str:
    """The goal of the ``Goal`` capability for an operator goal or for the
    own goal of the agent. Without the plan tools, the text names none."""
    return GOAL_FRAME.format(
        goal=goal.strip(),
        owner=GOAL_OWNERS[owner],
        plan=GOAL_PLAN if planning else GOAL_NO_PLAN,
    )


def plan_gap(items: Sequence[PlanItem]) -> str | None:
    """What remains of the goal by the plan, or ``None`` when the plan has
    steps and none of them is open."""
    if not items:
        return NO_PLAN
    open_items = [i for i in items if i.status in OPEN_STATUSES]
    if not open_items:
        return None
    lines = "\n".join(f"- [{i.status.value}] {i.content}" for i in open_items)
    return (
        f"These steps of the plan are open:\n{lines}\nDo them. Mark a step "
        "cancelled with the reason when it cannot be done. A step that waits "
        "for time or for data from outside stays pending: say so in the "
        "report. A later turn continues it."
    )


GoalState = Literal["open"]


def goal_state(items: Sequence[PlanItem]) -> GoalState | None:
    """The state of a goal at the end of a turn (review B2): ``None`` when
    the plan has steps and none of them is open, else ``"open"`` (an empty
    plan is open). pydantic-ai-harness accepts the ``blocked`` status only
    for a step with a dependency, so a step that waits for outside data
    stays ``pending``."""
    return None if plan_gap(items) is None else "open"


CLOSED_STATUSES = frozenset({TaskStatus.completed, TaskStatus.cancelled})


def plan_progress(before: Sequence[PlanItem], after: Sequence[PlanItem]) -> bool:
    """Whether a turn moved its plan on (review B2-R1): more closed steps
    (``completed`` or ``cancelled``), or a step with new content. A status
    change back and forth, a new step ID or a new ``active_form`` does not
    count."""

    def closed(items: Sequence[PlanItem]) -> int:
        return sum(i.status in CLOSED_STATUSES for i in items)

    added = {i.content for i in after} - {i.content for i in before}
    return closed(after) > closed(before) or bool(added)


@dataclass(frozen=True, slots=True)
class PlanVerifier:
    """The verify callable of the ``Goal`` capability: the plan in the store
    of the turn decides, not the claim of the model. The plan is
    self-reported: the model writes it with the plan tools.

    At the last output retry the verifier accepts the answer (review B2):
    the turn then ends ok with the answer as its progress report, and the
    goal stays active for a later turn."""

    store: PlanStore

    async def __call__(self, ctx: RunContext[None], _output: object, /) -> str | None:
        """What remains by the plan, or ``None``."""
        if ctx.retry >= ctx.max_retries:
            return None
        return plan_gap(await self.store.get_items())


def goal_capability(parts: CapabilityParts) -> Goal[None]:
    """The ``Goal`` capability of a turn. With an operator goal and a plan
    store, its verifier checks the plan. Without an operator goal, it holds
    the generic goal and never rejects an answer."""
    flags = parts.flags
    if not parts.goal.strip():
        return Goal(goal=GOAL)
    verify: GoalVerifier[None] | None = None
    if flags.planning and parts.plan is not None:
        verify = PlanVerifier(parts.plan)
    text = goal_text(parts.goal, parts.goal_owner, planning=flags.planning)
    return Goal(goal=text, verify=verify)


def judge_focus(goal: str) -> str | None:
    """The review focus of the trajectory judge for a turn with an active
    goal, or ``None`` (the built-in focus). The judge only advises: the
    verifier of ``Goal`` decides when the goal is met."""
    if not goal.strip():
        return None
    return JUDGE_GOAL_FOCUS.format(goal=goal.strip())


def helper_agent(parts: CapabilityParts) -> ModelAgent[None, str]:
    """The helper agent of the sub-agents and of the dynamic workflow: the
    summary model, the tools of the turn, no persistence. Its tool results
    have the same size limit as the results of the turn."""
    model, retries = agent_model(parts.side_model(PURPOSE_SUB_AGENT))
    return ModelAgent(
        model,
        name="helper",
        description=(
            "A helper with the same tools as you. Give it a self-contained "
            "task: it does not see this conversation."
        ),
        instructions=HELPER_INSTRUCTIONS,
        tools=list(parts.tools),
        output_type=str,
        retries={"tools": TOOL_RETRIES},
        capabilities=[*output_limits(), *retries],
    )


def turn_capabilities(parts: CapabilityParts) -> list[AbstractCapability[None]]:
    """The capabilities of one turn that the flags turn on."""
    return [*_prompt_capabilities(parts), *_model_capabilities(parts)]


def _prompt_capabilities(  # noqa: PLR0912 - one branch for each flag
    parts: CapabilityParts,
) -> list[AbstractCapability[None]]:
    """The capabilities that change the prompt, the settings or the tool
    loop, with no model call of their own."""
    flags = parts.flags
    out: list[AbstractCapability[None]] = []
    if flags.thinking:
        effort = thinking_effort(flags, parts.effort)
        out.append(Thinking(effort=effort))  # type: ignore[arg-type]
    if flags.announce_working_directory:
        out.append(AnnounceWorkingDirectory())
    if flags.report_stale_files:
        out.append(ReportStaleFiles())
    if flags.current_time:
        out.append(CurrentTime(timezone=parts.time_zone, precision="hour"))
    if flags.goal:
        out.append(goal_capability(parts))
    if flags.report_tool_errors:
        out.append(ReportToolErrors())
    if flags.handle_deferred_tool_calls:
        out.append(HandleDeferredToolCalls(handler=refuse_deferred))
    if flags.planning:
        out.append(Planning() if parts.plan is None else Planning(store=parts.plan))
    if flags.tool_search:
        out.append(ToolSearch(tools=_deferred))
    if flags.use_thread_executor:
        out.append(UseThreadExecutor(executor=_thread_pool()))
    if flags.memory and parts.memory is not None:
        out.append(Memory(store=parts.memory))
    if flags.background_tools:
        out.append(BackgroundTools(tools=list(BACKGROUND_TOOLS)))
    if flags.web_search:
        out.append(WebSearch(native=WebSearchTool(optional=True)))
    if flags.web_fetch:
        out.append(WebFetch(native=WebFetchTool(optional=True)))
    if flags.code_mode and parts.code_tools:
        out.append(CodeMode(tools=sorted(parts.code_tools)))
    if flags.refine_output:
        out.append(RefineOutput())
    return out


def _model_capabilities(parts: CapabilityParts) -> list[AbstractCapability[None]]:
    """The capabilities that make model calls of their own, on the summary
    model with a meter purpose."""
    flags = parts.flags
    side = parts.side_model
    out: list[AbstractCapability[None]] = []
    if flags.smart_search:
        out.append(SmartSearch(model=side(PURPOSE_SMART_SEARCH)))
    if flags.advisor:
        out.append(
            Advisor(side(PURPOSE_ADVISOR), native=False, max_uses=ADVISOR_MAX_USES)
        )
    if flags.file_understanding:
        out.append(
            FileUnderstanding(fallback_subagent_model=side(PURPOSE_FILE_UNDERSTANDING))
        )
    if flags.sub_agents or flags.dynamic_workflow:
        helper = helper_agent(parts)
        limits = UsageLimits(request_limit=HELPER_REQUESTS)
        if flags.sub_agents:
            # Keep agent_folders unset (no definitions from files): the
            # agent can write its tree, so it could define its own
            # sub-agents. The models menu stays empty for the same reason.
            out.append(
                SubAgents(
                    agents=[
                        SubAgent(
                            helper,
                            usage_limits=limits,
                            timeout_seconds=HELPER_TIMEOUT_SECONDS,
                            max_calls=HELPER_MAX_CALLS,
                        )
                    ],
                    max_depth=2,
                )
            )
        if flags.dynamic_workflow:
            out.append(
                DynamicWorkflow(
                    agents=[helper],
                    max_agent_calls=WORKFLOW_MAX_AGENT_CALLS,
                    sub_agent_usage_limits=limits,
                )
            )
    if flags.trajectory_judge:
        out.append(
            TrajectoryJudge(
                model=side(PURPOSE_JUDGE),
                every=JUDGE_EVERY,
                instructions=judge_focus(parts.goal),
            )
        )
    return out


def native_compaction(target: int) -> list[AbstractCapability[None]]:
    """The provider compaction of a turn: the trigger at the target, and
    ``NativeCompaction``."""
    return [CompactAtTarget(target_tokens=target), NativeCompaction()]
