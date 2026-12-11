"""The Pydantic AI and harness capabilities of a code turn (TASK-66.19).

Design-code-first section 19 lists them. The capabilities are fixed
(TASK-82.1): ``code/fixed.py`` holds the flags (``CAPABILITIES``), and no
setting turns one off. ``turn_capabilities`` builds the list for one turn
from these flags.

Safety rules:

- **Tool paths.** Code mode, the sub-agents, the dynamic workflow, the
  background tools and the tool search call the tools of the turn on
  another path. These tools are the functions of ``ConversationTools`` and
  of the file tools, so each call still goes through ``ToolExecutor.
  execute``: the scope check, shadow mode, the tool
  call count and the audit log. The helper agent of the sub-agents and of
  the dynamic workflow gets the same functions (``CapabilityParts.tools``),
  never a tool of its own.
- **Deferred calls.** ``HandleDeferredToolCalls`` refuses each deferred
  call: hagent has no approvals (TASK-159), and the tool executor decides
  each call.
- **Model calls.** Each model call of a capability (advisor, judge, smart
  search, file understanding) goes to the model of its job in the
  definition (``models.jobs``, else the chat model, TASK-143) through the
  model factory, so the meter counts it against the daily budget of the
  agent. The helper agent of the sub-agents and of the
  dynamic workflow runs on the chat model, or on a model of the menu of
  ``delegate_task`` (``model_menu``, TASK-123). ``PurposeModel`` gives
  each one its own meter purpose (``code_<capability>``). The refine round
  and the provider compaction are requests of the chat model.
- **Provider tools.** Web search and web fetch run at the provider. The
  native tools are optional: a model that does not support one leaves it
  out, and the turn does not fail.
- **Eager set.** Each request sends only the tools of ``EAGER_TOOLS`` in
  full. The tool search defers each other tool (TASK-124).
- **Code mode.** The harness ``CodeMode`` (Monty), not ``IPythonCodeMode``.
  ``IPythonCodeMode`` is not a sandbox: the model code would run as the app
  process, with administrator access to HA. Monty does not run the
  environment of the agent and the client library: the ``hagent`` program
  and the client library in ``run_command`` do (TASK-84).
"""

from __future__ import annotations

import json
import math
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
    Sequence,
)
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, tzinfo
from typing import TYPE_CHECKING, Any

from pydantic_ai import Agent as ModelAgent
from pydantic_ai import Tool as ModelTool
from pydantic_ai.capabilities import (
    AbstractCapability,
    CompactionThreshold,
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
from pydantic_ai.exceptions import (
    ModelRetry,
    SkipToolExecution,
    ToolFailed,
    ToolFailedError,
    ToolRetryError,
)
from pydantic_ai.messages import ToolReturn
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.native_tools import WebFetchTool, WebSearchTool
from pydantic_ai.tools import DeferredToolResults, ToolDenied
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset, FunctionToolset
from pydantic_ai.usage import UsageLimits
from pydantic_ai_harness.advisor import Advisor
from pydantic_ai_harness.announce_current_time import AnnounceCurrentTime
from pydantic_ai_harness.announce_working_directory import AnnounceWorkingDirectory
from pydantic_ai_harness.background_tools import BackgroundTools
from pydantic_ai_harness.code_mode import CodeMode
from pydantic_ai_harness.dynamic_workflow import DynamicWorkflow
from pydantic_ai_harness.goal import Goal, GoalVerifier
from pydantic_ai_harness.memory import Memory
from pydantic_ai_harness.planning import Planning, PlanStore
from pydantic_ai_harness.refine_output import RefineOutput
from pydantic_ai_harness.report_stale_files import ReportStaleFiles
from pydantic_ai_harness.report_tool_errors import ReportToolErrors
from pydantic_ai_harness.smart_search import SmartSearch
from pydantic_ai_harness.sub_agents import ModelOption, SubAgent, SubAgents
from pydantic_ai_harness.tool_output_limits import (
    GREP_TOOL_NAME,
    GREP_TOOL_RESULT_KIND,
    READ_TOOL_NAME,
    READ_TOOL_RESULT_KIND,
    Band,
    OverflowStore,
    Passthrough,
    Spill,
    ToolOutputLimits,
    Truncate,
    json_lines,
)
from pydantic_ai_harness.trajectory_judge import TrajectoryJudge, TrajectoryVerdict

from hagent_app.agents.definition import ModelRef
from hagent_app.code.redaction import SecretRedactor
from hagent_app.providers.allowed_models import model_key
from hagent_app.providers.errors import ProviderError
from hagent_app.providers.meter import current_purpose
from hagent_app.providers.retry import agent_model
from hagent_app.providers.usage import MODEL_CHOICE_LINE, UsageWindow

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
    from pydantic_ai.models import (
        Model,
        ModelRequestContext,
        ModelRequestParameters,
        StreamedResponse,
    )
    from pydantic_ai.settings import ModelSettings
    from pydantic_ai.tools import DeferredToolRequests, ToolDefinition
    from pydantic_ai_harness.memory import MemoryStore

    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.code.fixed import Capabilities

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
# Runaway detectors only (TASK-117): the cost budget is the real guardrail,
# so each count and time limit sits far above legitimate use.
# The notes of the model menu of delegate_task (model_menu, TASK-123).
MENU_NOTE_CHAT = (
    "your own chat model: design work or a risky change that needs the same "
    "skill as you"
)
# The note of the chat model when the menu has no sub-agent default (the
# default falls back, TASK-168): a delegation with no model then runs on the
# chat model.
MENU_NOTE_CHAT_DEFAULT = (
    "your own chat model, the default: tasks that need the same skill as you"
)
# The note of the sub-agent default (TASK-168), the model of a delegation
# that names no model.
MENU_NOTE_DEFAULT = (
    "the default: a light model for a bounded task (search, summary, test "
    "run, data check)"
)
MENU_NOTE_JOB = "your {job} job model: pick it for the task that it suits"
# The window (days) of the measured sub-agent cost in a menu note (TASK-222).
MENU_USAGE_WINDOW: UsageWindow = "7d"
MENU_USAGE_DAYS = 7
# The most advisor calls of one turn.
ADVISOR_MAX_USES = 100
# The judge reviews the turn after each of so many model requests.
JUDGE_EVERY = 10
# The limits of the helper agent (a sub-agent or a workflow call), runaway
# detectors only. A workflow shares HELPER_REQUESTS among its parallel
# helpers, so the value leaves room for many of them.
HELPER_REQUESTS = 1000
HELPER_MAX_CALLS = 100
HELPER_TIMEOUT_SECONDS = 7200.0
WORKFLOW_MAX_AGENT_CALLS = 100
# The tools that can run in the background: slow, and with a result that
# the model can wait for.
BACKGROUND_TOOLS = ("run_command",)
# The tools that each request sends in full (TASK-124). The set comes from
# measured usage: the tools with the most direct calls in 326 live turns
# (3197 calls), and the tools that the turn contract needs (the goal tools,
# load_capability and the tool search). The tool search defers each other
# tool: the model finds it with a query, and each request then sends a
# shorter tool list. A name of a tool that a turn does not have is no error.
EAGER_TOOLS = frozenset(
    {
        # Measured usage, most calls first.
        "read_file",
        "edit_file",
        "run_command",
        "update_task_statuses",
        "git__status",
        "git__commit",
        "git__diff",
        "update_task_status",
        "search_files",
        "logs__read",
        "read_plan",
        "run_code",
        "write_plan",
        "logs__invocations",
        "smart_search",
        "write_file",
        "logs__errors",
        "list_directory",
        "search_conversation_history",
        # TASK-171: the outline comes before a read of a large file.
        "file_outline",
        # The turn contract.
        "set_goal",
        "claim_goal_done",
        "wait_for_milestone",
        # TASK-158: the pins of chat messages for the operator.
        "self__pin",
        "self__unpin",
        "load_capability",
        "tool_search",
        # The context tools (TASK-121): the prompt asks for them at a break
        # in the work, so the model must see them without a search.
        "compact_context",
        "prune_tool_result",
        # TASK-167: the notice of a reset points the model at the work log.
        "search_work_log",
        "read_work_log",
        # TASK-168: the advisor is always visible, so the model asks it
        # before a risky change without a search first.
        "advisor",
        # TASK-230: the prompt asks for a look at the installed skills at
        # the start of a task.
        "list_skills",
        "load_skill",
        "read_skill_file",
    }
)
# The description of the search tool where the search runs in hagent (the
# local ``search_tools``, a provider with no native search, TASK-124). The
# default description says that the search cannot find the tools of a
# capability, so a model could skip the search for the helper or the
# advisor. A provider with a native hosted search uses its own text.
TOOL_SEARCH_DESCRIPTION = (
    "Find a tool that you need but do not see. The search finds each "
    "deferred tool of this turn: delegate_task (a helper agent), "
    "run_workflow, the memory tools (read_memory, write_memory, "
    "search_memory), the HA tools (ha__get_state, ha__find_entities, "
    "ha__get_history, ha__get_statistics, ha__call_service), the knowledge "
    "tools (knowledge__list, knowledge__read, knowledge__search, "
    "knowledge__write), the llm tools (llm__ask, and llm__decide for each "
    "yes or no, choice or score judgement), output__set, and the rarely "
    "used file and git tools. Search with words of the task, for example "
    "'state of an entity' or 'yes or no judgement'. If no tool is found, "
    "do not retry with the same words."
)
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
# The review round of ``RefineOutput`` (TASK-114). The harness default asks
# for "anything unclear or unsupported", and the agents answered with the
# same reply and more hedges. This text asks for a fix of real errors only.
REFINE_INSTRUCTIONS = (
    "Check your last answer against the request. If a fact in it is wrong or "
    "a requested part is missing, fix it, with tools where needed. Do not add "
    "caveats, hedges or limits that the answer did not need. Then give the "
    "complete final answer again, revised or unchanged, without the check "
    "itself."
)
# The guidance of ``Planning`` (TASK-114). It replaces the harness text
# "for multi-step work, call it first": the plan of a code agent persists
# across turns and holds the milestones of its goal.
PLANNING_GUIDANCE = (
    "Your plan persists across turns. It holds the milestones of your goal, "
    "not the steps of one turn: write each milestone with `write_plan` when "
    "you set or revise the goal, and pass the full plan each time. Keep one "
    "step `in_progress`, and mark a step `completed` as soon as it is done. "
    "Use `add_task` to add one step, `update_task_status` or "
    "`update_task_statuses` to change the status of steps, and `read_plan` "
    "to see the step IDs."
)
# TASK-170: the plan archive. Static text, so the instructions stay
# cache-stable; the turn prompt gives the count of archived steps.
PLAN_ARCHIVE_GUIDANCE = (
    "At the start of each turn, the app moves the completed and cancelled "
    "steps out of your plan to `.hagent/plan-archive.jsonl`. Your plan then "
    "holds the open steps and the steps that you finished in this turn. "
    "Read that file when you need an earlier step."
)
# The most output retries of a turn with a goal: each rejection of the goal
# verifier uses one. A runaway limit only (TASK-117, TASK-118): the verifier
# accepts an answer only in a turn-end state and reads no retry count, so
# this value does not change when an ok turn ends. A model that varies its
# answer and never reaches a turn-end state ends here, not ok. A model that
# repeats one answer meets the hard stop of DetectLoops first (12 equal
# answers in a row): in a goal turn only a verifier rejection makes a final
# answer come again, so that stop counts rejections of one answer. The
# harness Goal capability raises each rejection as a ``ModelRetry`` against
# this same budget; it keeps no count of its own.
GOAL_RETRIES = 50
# The retries of one tool for each agent of a turn (TASK-94): a tool that
# fails so many times in a row goes back to the model each time, and the
# next failure ends the turn. A success of the tool resets its count. The
# loop nudge (DetectLoops, three equal results) reaches the model first, and
# the count bounds a model that changes its arguments each time. A
# runaway detector only (TASK-117).
TOOL_RETRIES = 25
DEFERRED_REFUSAL = (
    "This call needs a decision outside the tool executor, and a code turn "
    "has none. The tool executor decides each call by the scope of the agent."
)
# TASK-168: when to ask the advisor (a stronger model than the chat
# model). The text is general: no rule for one incident.
ADVISOR_GUIDANCE = (
    "The `advisor` tool asks a stronger model. Ask it before a risky or "
    "irreversible change to HA or to your own code, when two attempts at the "
    "same problem failed, and when a design choice has no clear winner. Give "
    "it the full question and the relevant facts: it does not see this "
    "conversation."
)
# TASK-168: which model a sub-agent gets.
SUB_AGENT_GUIDANCE = (
    "When you delegate, use the lightest model that can do a bounded task "
    "(search, summary, test run, data check). Use your chat model or a "
    "stronger one only for design work or a risky change. " + MODEL_CHOICE_LINE
)
# TASK-171: how to find and read code at a low cost. The text is general:
# no rule for one incident. The harness ``SmartSearch`` adds its own text
# when the turn has ``smart_search``.
FILE_READING_GUIDANCE = (
    "Search before you read. Use `search_files` for exact text and for "
    "every occurrence (a rename, all call sites), and `smart_search`, when "
    "you have it, to find where a behaviour is handled. Before you read a "
    "large file, call `file_outline`. Then read only the lines that you "
    "need with `read_file` `offset` and `limit`. A read without `limit` "
    "returns at most 100 lines."
)
HELPER_INSTRUCTIONS = (
    "You are a helper of a code agent of hagent. Do the task that you get, "
    "with the tools that you have, and answer with a short report of what "
    "you found or did. The task text is from the code agent."
)
# TASK-173: the spill of a large tool result. A result from
# ``TOOL_RESULT_CHARS`` on goes to the spill store of the turn
# (``code/spill_store.py``), and the model gets a preview of so many
# characters with the handle.
SPILL_PREVIEW_CHARS = 2_000
# The name of the code mode tool of the harness ``CodeMode``.
RUN_CODE = "run_code"
# The file read of hagent: it caps its own result and has its own read
# window (``offset``, ``limit``), so a spill would only copy the file.
READ_FILE = "read_file"
# The work log tools (TASK-167): each returns a bounded page of a stored
# result. The harness exempts them by kind, and the per_tool rule says so
# here too.
WORK_LOG_TOOLS = ("search_work_log", "read_work_log")
# TASK-173: when to use run_code. The text is general: no rule for one
# incident. It names the cost reason, because each later request sends a
# tool result again.
CODE_MODE_GUIDANCE = (
    "`run_code` runs Python that calls your tools as functions and returns "
    "only what the code returns. Use it when a result would be large (for "
    "example history, logs or entity lists) and when several calls feed one "
    "answer: filter, count or aggregate in the code, and return only the "
    "fields, rows or totals that you need. Each tool result stays in the "
    "conversation and each later request sends it again, so a small result "
    "costs less for the rest of the turn."
)
# The note at the end of the run_code description, the same advice in
# short.
CODE_MODE_TOOL_NOTE = (
    "\n\nUse this tool for a large result or for several calls that feed "
    "one answer: return only the fields, rows or totals that you need. Each "
    "tool result is sent again with each later request, so a small result "
    "costs less."
)
# TASK-173: how to read a spilled result, and how long it stays.
SPILL_GUIDANCE = (
    "A tool result above {chars:,} characters is stored, and you get a "
    "preview with a handle. Read the stored result with `read_tool_result` "
    "or search it with `grep_tool_result`. One read returns at most one "
    "page below {chars:,} characters, so read in small pages, or use "
    "`pattern`. A stored result lives until the "
    "end of the turn. After that, find it with `search_work_log`, or call "
    "the tool again. To keep a large result out of the conversation, call "
    "the tool in `run_code` and return only what you need."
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
    """True when the provider of ``model`` compacts on demand: the OpenAI
    Responses API, or a Claude model on the direct Anthropic provider
    (TASK-195). OpenRouter models, also its Claude models, do not."""
    return bool(model.profile.get("supports_compaction_on_demand", False))


def refuse_deferred(
    _ctx: RunContext[None], requests: DeferredToolRequests
) -> DeferredToolResults:
    """Refuse each deferred call: the harness approval requests and the
    external calls. hagent has no approvals (TASK-159)."""
    denied = ToolDenied(DEFERRED_REFUSAL)
    return DeferredToolResults(
        approvals={call.tool_call_id: denied for call in requests.approvals},
        calls={call.tool_call_id: denied for call in requests.calls},
    )


@dataclass
class Guidance(AbstractCapability[None]):
    """Static instructions that come with a capability (TASK-168). The text
    is the same at each request, so the prompt cache holds."""

    text: str

    def get_instructions(self) -> str:
        return self.text


def _deferred(_ctx: RunContext[None], tool_def: Any) -> bool:
    """True for each tool outside the eager set: the tool search defers it.
    The spill tools (``read_tool_result``, ``grep_tool_result``) are never
    deferred (TASK-173): a spill marker names them, so the model must see
    them without a search. Without a spill band, ``output_limits`` hides
    them."""
    name = str(tool_def.name)
    return name not in EAGER_TOOLS and name not in _RESULT_TOOLS


@dataclass
class DirectCodeMode(CodeMode[None]):
    """The harness ``CodeMode`` over its own copy of the core tools.

    The harness ``CodeMode`` puts each tool either in ``run_code`` or on
    the wire, never in both. This one wraps only ``sandboxed``, the core
    tools, in ``run_code``, and leaves the tools of the turn as they are.
    So each core tool is a direct tool (deferred by the tool search unless
    it is in ``EAGER_TOOLS``) and also a function of ``run_code`` for a
    batch of calls (TASK-124). Both are the same ``ModelTool``: each call
    goes through ``ToolExecutor.execute``. The copies are outside the tool
    search, so ``run_code`` has each of them from the first request.
    """

    sandboxed: Sequence[ModelTool[None]] = ()

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[None]
    ) -> AbstractToolset[None] | None:
        code = super().get_wrapper_toolset(FunctionToolset(list(self.sandboxed)))
        if code is None:
            return None
        # TASK-173: the run_code description ends with CODE_MODE_TOOL_NOTE.
        return CombinedToolset([toolset, code.prepared(_with_code_mode_note)])


async def _with_code_mode_note(
    _ctx: RunContext[None], tool_defs: list[ToolDefinition]
) -> list[ToolDefinition]:
    """The tool definitions with ``CODE_MODE_TOOL_NOTE`` at the end of the
    ``run_code`` description (TASK-173)."""
    return [
        replace(t, description=(t.description or "") + CODE_MODE_TOOL_NOTE)
        if t.name == RUN_CODE
        else t
        for t in tool_defs
    ]


def thinking_effort(flags: Capabilities, effort: str | None) -> str | None:
    """The reasoning effort that the requests of a turn carry: the effort of
    the chat model, or ``DEFAULT_EFFORT`` when the ``thinking`` capability
    is on and the chat model names none. ``None``: nothing is sent."""
    if not flags.thinking:
        return effort
    return effort or DEFAULT_EFFORT


_RESULT_TOOLS = frozenset({READ_TOOL_NAME, GREP_TOOL_NAME})
# The run ID and the ``tool_call_id`` of the ``run_code`` call that runs now
# in this task, or ``None`` (TASK-173). ``CodeModeHints`` sets it. A task
# that a tool starts copies the context, so the run ID keeps the mark out
# of the runs of other agents (a peer turn that ``peer.send`` starts).
RUN_CODE_CALL: ContextVar[tuple[str | None, str] | None] = ContextVar(
    "hagent_run_code", default=None
)
# The room for the header and the note of a spill read: a page of
# ``read_tool_result`` or ``grep_tool_result`` stops at the band minus so
# many characters.
SPILL_PAGE_ROOM = 500


def _without_result_tools(
    _ctx: RunContext[None], tool_defs: list[ToolDefinition]
) -> list[ToolDefinition]:
    return [t for t in tool_defs if t.name not in _RESULT_TOOLS]


def nested_in_run_code(ctx: RunContext[None], call: ToolCallPart) -> bool:
    """True when ``call`` is a tool call of the code of a ``run_code`` call:
    a ``run_code`` call of the same run runs now, and ``call`` is not that
    call."""
    parent = RUN_CODE_CALL.get()
    return (
        parent is not None
        and parent[0] == ctx.run_id
        and call.tool_call_id != parent[1]
    )


@dataclass
class HagentOutputLimits(ToolOutputLimits[None]):
    """The harness ``ToolOutputLimits`` with four hagent rules (TASK-173,
    TASK-215).

    - Each result loses the forms of the secret values (``secrets``, the
      link secret, the HA token and the API keys) first, before each other
      rule (``code/redaction.py``). So the model, the spill store and the
      brain files never get a secret, also not a part of a secret that a
      band cuts. The replacement is a fixed text, so the same result gives
      the same text in each request, and the prompt cache prefix stays
      stable. This applies to a tool call of the code of ``run_code`` too,
      and to the message of a retry or a failure of a tool
      (``wrap_tool_execute``).

    - A tool call of the code of ``run_code`` keeps its full result. The
      harness runs the capability hooks for these nested calls too, so
      without this rule the code would get a cut text or a spill marker in
      place of the data. Only the result of ``run_code`` itself is reduced.
      The rule applies only in the run of the ``run_code`` call.
    - The core tools return JSON text on one line. A result that is JSON
      text and reaches a band goes to the harness as data, so a spill is
      stored one record or one field on each line (the serializer) and
      ``grep_tool_result`` and ``read_tool_result`` can page it. When the
      serializer makes the data shorter than the band, the bands act on
      the original text.
    - A page of ``read_tool_result`` or ``grep_tool_result`` stays below
      the band (``_page``). The harness allows 50,000 characters.

    The capabilities run their ``after_tool_execute`` hooks in reverse
    order, so the capabilities before this one in the list (the step
    persistence, the work log) get the redacted result.
    """

    # The secret values now (``ConversationParts.secrets``), read at each
    # result, so that a new key is redacted from the next result on.
    secrets: Callable[[], Iterable[str]] = field(default=tuple, repr=False)
    _redactor: SecretRedactor | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def redact(self, result: Any) -> Any:
        """``result`` with each form of a secret value replaced. A
        ``ToolReturn`` keeps its type: its value and its text content are
        redacted, its metadata goes to no model and stays."""
        if self._redactor is None:
            self._redactor = SecretRedactor(self.secrets)
        redactor = self._redactor
        if isinstance(result, ToolReturn):
            content = result.content
            if isinstance(content, str):
                content = redactor.text(content)
            elif content is not None:
                content = [
                    redactor.text(c) if isinstance(c, str) else c for c in content
                ]
            return replace(
                result,
                return_value=self.redact(result.return_value),
                content=content,
            )
        if isinstance(result, str):
            return redactor.text(result)
        return redactor.value(result)

    async def wrap_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: Callable[[dict[str, Any]], Awaitable[Any]],
    ) -> Any:
        """A retry or a failure of a tool goes to the model as a message
        (``ModelRetry``, ``ToolFailed``). It loses the secret values too.
        A hook of another capability can raise these errors as they are, or
        give a result with ``SkipToolExecution``, which no
        ``after_tool_execute`` sees (a refusal of the guard). These lose the
        secret values here too. The new error has no cause, so no traceback
        keeps the old text."""
        try:
            return await super().wrap_tool_execute(
                ctx, call=call, tool_def=tool_def, args=args, handler=handler
            )
        except SkipToolExecution as err:
            result = self.redact(err.result)
            if result is err.result or result == err.result:
                raise
            raise SkipToolExecution(result) from None
        except ModelRetry as err:
            message = self.redact(err.message)
            if message == err.message:
                raise
            raise ModelRetry(message) from None
        except ToolFailed as err:
            message = self.redact(err.message)
            if message == err.message:
                raise
            raise ToolFailed(message) from None
        except ToolRetryError as err:
            part = err.tool_retry
            content = self.redact(part.content)
            if content == part.content:
                raise
            raise ToolRetryError(replace(part, content=content)) from None
        except ToolFailedError as err:
            failed = err.tool_failed
            content = self.redact(failed.content)
            if content == failed.content:
                raise
            raise ToolFailedError(replace(failed, content=content)) from None

    async def after_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        result = self.redact(result)
        if nested_in_run_code(ctx, call):
            return result
        if tool_def.tool_kind in _SPILL_READ_KINDS:
            return self._page(tool_def, args, result)
        value = self._as_data(call, result)
        if value is not None:
            reduced = await super().after_tool_execute(
                ctx, call=call, tool_def=tool_def, args=args, result=value
            )
            if reduced is not value:
                return reduced
            # The serializer made the data shorter than the band, but the
            # original text reaches it: the bands act on the original text.
        return await super().after_tool_execute(
            ctx, call=call, tool_def=tool_def, args=args, result=result
        )

    async def before_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        """A ``read_tool_result`` call with ``unit="bytes"`` reads at most
        one page (``_page_chars``). The harness allows 50,000."""
        page = self._page_chars()
        limit = args.get("limit")
        if (
            tool_def.tool_kind == READ_TOOL_RESULT_KIND.id
            and args.get("unit") == "bytes"
            and page is not None
            and isinstance(limit, int)
            and limit > page
        ):
            return {**args, "limit": page}
        return args

    def _page_chars(self) -> int | None:
        """The most characters of the body of one spill read: the lowest
        band minus ``SPILL_PAGE_ROOM``, or ``None`` without a band."""
        if not self.bands:
            return None
        return max(min(b.over for b in self.bands) - SPILL_PAGE_ROOM, 1)

    def _page(self, tool_def: ToolDefinition, args: dict[str, Any], result: Any) -> Any:
        """A page of ``read_tool_result`` or ``grep_tool_result`` cut to
        whole lines within ``_page_chars``. The harness exempts these tools
        from the bands, and its own cap is 50,000 characters. The note names
        the next ``offset`` of a forward line read."""
        page = self._page_chars()
        if page is None or not isinstance(result, str) or len(result) <= page:
            return result
        header, _, body = result.partition("\n")
        kept: list[str] = []
        size = len(header)
        for line in body.split("\n"):
            if size + 1 + len(line) > page:
                break
            kept.append(line)
            size += 1 + len(line)
        if not kept:
            cut = body[: max(page - len(header) - 1, 0)]
            note = (
                f"[hagent: the line is cut at {page:,} characters. Read it "
                'with unit="bytes" and offset.]'
            )
            return f"{header}\n{cut}\n{note}"
        note = _page_note(tool_def, args, len(kept), page)
        return "\n".join([header, *kept, note])

    def _as_data(
        self, call: ToolCallPart, result: Any
    ) -> list[Any] | dict[str, Any] | None:
        """The JSON data of a text result that reaches a band of ``bands``,
        or ``None``. The size check uses the original text, so the layout of
        the serializer does not move a result into a band. A tool with a
        per_tool rule keeps its text."""
        if self.serializer is None or call.tool_name in self.per_tool:
            return None
        if not isinstance(result, str) or not self.bands:
            return None
        if len(result) < min(b.over for b in self.bands):
            return None
        return _json_value(result)


_SPILL_READ_KINDS = frozenset({READ_TOOL_RESULT_KIND.id, GREP_TOOL_RESULT_KIND.id})


def _page_note(
    tool_def: ToolDefinition, args: dict[str, Any], shown: int, page: int
) -> str:
    """The note under a spill read that ``_page`` cut after ``shown``
    lines."""
    head = f"[hagent: the page stops at {page:,} characters, after {shown} lines."
    forward = (
        tool_def.tool_kind == READ_TOOL_RESULT_KIND.id
        and args.get("unit", "lines") == "lines"
        and not args.get("from_end")
    )
    if forward:
        offset = int(args.get("offset", 0)) + shown
        return f"{head} Read on with offset={offset}, or use a smaller limit.]"
    if tool_def.tool_kind == READ_TOOL_RESULT_KIND.id:
        return f"{head} Use a smaller limit or a pattern.]"
    return f"{head} Use a narrower pattern or a smaller max_matches.]"


def _json_value(result: Any) -> list[Any] | dict[str, Any] | None:
    """The JSON list or object of a text result, or ``None``."""
    if not isinstance(result, str) or not result.startswith(("[", "{")):
        return None
    try:
        value = json.loads(result)
    except ValueError:
        return None
    return value if isinstance(value, (list, dict)) else None


def output_limits(
    max_chars: int = TOOL_RESULT_CHARS,
    *,
    store: OverflowStore | None = None,
    secrets: Callable[[], Iterable[str]] = tuple,
) -> list[AbstractCapability[None]]:
    """The tool result limits of a turn (``HagentOutputLimits``). Each
    result loses the forms of ``secrets`` first (TASK-215).

    With ``store`` (TASK-173): one ``Spill`` band from ``max_chars`` on,
    with a ``Truncate`` fallback when the store cannot take the result. The
    model gets a preview and a handle, and reads the result with
    ``read_tool_result`` and ``grep_tool_result``. The per_tool rules:
    ``read_file`` truncates (it caps its own result and has its own read
    window), and the work log tools pass through. ``SPILL_GUIDANCE`` tells
    the model how to read a spill.

    Without ``store``: one ``Truncate`` band, and a filter that hides
    ``read_tool_result`` and ``grep_tool_result``. These tools read only
    spilled results, and a band that truncates spills none. So they could
    never return a result, and each request would send them for nothing."""
    truncate = Truncate(max_chars=max_chars)
    if store is None:
        bands = [Band(over=max_chars, action=truncate)]
        return [
            HagentOutputLimits(bands=bands, secrets=secrets),
            PrepareTools(_without_result_tools),
        ]
    spill = Spill(preview_chars=SPILL_PREVIEW_CHARS, then=truncate)
    per_tool: dict[str, list[Band]] = {
        READ_FILE: [Band(over=max_chars, action=truncate)]
    }
    per_tool.update(
        {name: [Band(over=0, action=Passthrough())] for name in WORK_LOG_TOOLS}
    )
    limits = HagentOutputLimits(
        bands=[Band(over=max_chars, action=spill)],
        per_tool=per_tool,
        store=store,
        serializer=json_lines,
        secrets=secrets,
    )
    return [limits, Guidance(SPILL_GUIDANCE.format(chars=max_chars))]


@dataclass
class CodeModeHints(AbstractCapability[None]):
    """The hagent parts of code mode (TASK-173).

    - ``CODE_MODE_GUIDANCE`` in the instructions: when to use ``run_code``.
      ``DirectCodeMode`` adds ``CODE_MODE_TOOL_NOTE`` at the end of the
      ``run_code`` description.
    - The mark of the running ``run_code`` call (``RUN_CODE_CALL``) for
      ``HagentOutputLimits``. The nested calls of the code run in the task
      of the ``run_code`` call, so they see the mark.
    """

    def get_instructions(self) -> str:
        return CODE_MODE_GUIDANCE

    async def wrap_tool_execute(
        self,
        ctx: RunContext[None],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: Callable[[dict[str, Any]], Awaitable[Any]],
    ) -> Any:
        if call.tool_name != RUN_CODE or nested_in_run_code(ctx, call):
            return await handler(args)
        token = RUN_CODE_CALL.set((ctx.run_id, call.tool_call_id))
        try:
            return await handler(args)
        finally:
            RUN_CODE_CALL.reset(token)


@dataclass(frozen=True, slots=True)
class CapabilityParts:
    """What ``turn_capabilities`` needs from the turn.

    - ``flags``: the capability flags of the definition.
    - ``effort``: the reasoning effort that the requests carry
      (``thinking_effort``), or ``None``.
    - ``side_model``: the job model of a meter purpose (``models.jobs``,
      else the chat model, TASK-143). It retries at the model
      (``RetryingModel``) when the job model does.
    - ``time_zone``: the time zone of HA.
    - ``tools``: the tools of the helper agent: the tool functions of the
      turn, each one through the tool executor.
    - ``code_tools``: the names of the core tools of ``tools`` that code
      mode also puts in ``run_code`` (``DirectCodeMode``).
    - ``memory``: the memory store behind the tool executor, or ``None``
      (no file tools in the turn).
    - ``goal``: the goal text of the harness ``Goal`` capability
      (``code/goal.py``), or empty: the generic goal. ``verify``: the goal
      verifier (``GoalState.verify``), or ``None``. ``judge_focus``: the
      review focus of the trajectory judge, or ``None``. ``on_verdict``:
      records each review of the trajectory judge (TASK-224,
      ``code/outcomes.py``), or ``None``.
    - ``plan``: the plan store of the turn, or ``None`` (a new plan for each
      run). The runner loads it from the brain folder of the agent.
    - ``helper_model``: the model of the helper agent: the sub-agent
      default (TASK-168), else the chat model of the agent, with the
      sub-agent meter purpose (TASK-123). ``None``: the side model of that
      purpose (the chat model).
    - ``sub_models``: the model menu of ``delegate_task`` (``model_menu``),
      or empty: no menu, and the tool has no ``model`` argument.
    - ``secrets``: the secret values that the tool results of the helper
      agent lose (TASK-215), as the results of the turn.
    """

    flags: Capabilities
    effort: str | None
    side_model: Callable[[str], Model]
    time_zone: tzinfo = UTC
    tools: Sequence[ModelTool[None]] = ()
    code_tools: frozenset[str] = frozenset()
    memory: MemoryStore | None = None
    goal: str = ""
    verify: GoalVerifier[None] | None = None
    judge_focus: str | None = None
    on_verdict: Callable[[TrajectoryVerdict], None] | None = None
    plan: PlanStore | None = None
    helper_model: Model | None = None
    sub_models: Mapping[str, ModelOption] = field(
        default_factory=dict[str, ModelOption]
    )
    secrets: Callable[[], Iterable[str]] = tuple


def goal_capability(parts: CapabilityParts) -> Goal[None]:
    """The harness ``Goal`` capability of a turn (TASK-100): the goal of the
    agent with the goal verifier, or the generic goal with no verifier.

    ``headless=False`` (TASK-114): the harness text of a headless goal says
    that nobody can answer and adds "do not ... claim success without
    evidence". The operator can answer a pinned chat message (``self__pin``),
    the verifier checks each claim, and the preamble holds the safety
    rules."""
    if not parts.goal.strip():
        return Goal(goal=GOAL, headless=False)
    return Goal(goal=parts.goal, verify=parts.verify, headless=False)


def helper_agent(parts: CapabilityParts) -> ModelAgent[None, str]:
    """The helper agent of the sub-agents and of the dynamic workflow: the
    sub-agent default model (``helper_model``: the installation default
    ``sub_agent``, else the chat model, TASK-168), the tools of the turn, no
    persistence. Its tool results have the same size limit as the results
    of the turn."""
    base = parts.helper_model
    if base is None:
        base = parts.side_model(PURPOSE_SUB_AGENT)
    model, retries = agent_model(base)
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
        capabilities=[*output_limits(secrets=parts.secrets), *retries],
    )


def usd_text(cost: float) -> str:
    """A cost in USD with two significant digits, in fixed notation (no
    exponent): ``0.000012``, ``0.0031``, ``0.25``, ``3.4``, ``12``."""
    if cost <= 0 or not math.isfinite(cost):
        return "0"
    decimals = max(0, 1 - math.floor(math.log10(cost)))
    text = f"{cost:.{decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def menu_fact(
    tier: str | None, sub_agent: Mapping[str, Any] | None, days: int
) -> str | None:
    """The facts of one model for its menu note (TASK-222, TASK-223): the
    operator tier, and the measured mean cost of one sub-agent call
    (purpose ``code_sub_agent``) with the window and the call count. Only
    that purpose: the cost of another purpose says little about a
    delegation. ``None`` when there is no fact."""
    parts: list[str] = []
    if tier:
        parts.append(tier)
    cost = None if sub_agent is None else sub_agent.get("usd_per_call_mean")
    if sub_agent is not None and isinstance(cost, int | float):
        parts.append(
            f"~USD {usd_text(cost)} per sub-agent call, {days} d, "
            f"{int(sub_agent['calls']):,} calls"
        )
    return " — ".join(parts) or None


def model_menu(
    definition: AgentDefinition,
    build: Callable[[ModelRef], Model],
    *,
    default: ModelRef | None = None,
    facts: Callable[[str, str], str | None] | None = None,
) -> dict[str, ModelOption]:
    """The model menu of ``delegate_task`` (TASK-123), keyed by model key
    (``<provider>/<model>``).

    The menu holds ``default`` (the installation default of a sub-agent,
    TASK-168), the chat model and each job model of the agent
    (``models.jobs``), each with a note. A delegation that names no model
    runs on ``default``, else on the chat model (``helper_agent``). With no
    ``default`` on the menu, the note of the chat model says that it is the
    default. The core has no
    model allowlist (TASK-157), and the harness needs a closed menu, so the
    menu holds the models that the agent chose in its core. A model is on
    the menu only if ``build`` makes it. ``build`` gives the model with the
    sub-agent meter purpose. It raises ``ModelUnknownError`` when the app
    does not know the model, ``ModelNotAllowedError`` when the installation
    list of allowed models (TASK-109) does not allow it, and another
    ``ProviderError`` when it cannot make the model (for example, no API
    key). The menu then skips the model, so one bad entry does not stop the
    turn, and a model off the menu never gets a request: the harness refuses
    its key before the delegation starts. A menu with one model is no
    choice, so the result is then empty.

    ``facts`` gives the facts of a model (provider, model) for its note
    (``menu_fact``), or ``None``. The note then ends with them.
    """
    models = definition.models
    candidates: list[tuple[ModelRef, str]] = []
    if default is not None:
        candidates.append((default, MENU_NOTE_DEFAULT))
    candidates.append((models.chat, MENU_NOTE_CHAT))
    candidates += [
        (ref, MENU_NOTE_JOB.format(job=job)) for job, ref in models.jobs.items()
    ]
    menu: dict[str, ModelOption] = {}
    for ref, note in candidates:
        key = model_key(ref.provider, ref.model)
        if key in menu:
            continue
        try:
            model = build(ref)
        except ProviderError:
            continue
        menu[key] = ModelOption(model, description=note)
    chat = model_key(models.chat.provider, models.chat.model)
    if chat in menu and (
        default is None or model_key(default.provider, default.model) not in menu
    ):
        # No default on the menu: a delegation with no model runs on the
        # chat model, so its note says that it is the default.
        menu[chat] = ModelOption(menu[chat].model, description=MENU_NOTE_CHAT_DEFAULT)
    if facts is not None:
        refs = {model_key(r.provider, r.model): r for r, _ in candidates}
        for key, option in menu.items():
            ref = refs[key]
            fact = facts(ref.provider, ref.model)
            if fact:
                menu[key] = ModelOption(
                    option.model, description=f"{option.description} ({fact})"
                )
    return menu if len(menu) > 1 else {}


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
        # ty: the effort is a configured string; Pydantic AI checks the value.
        out.append(Thinking(effort=effort))  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    if flags.announce_working_directory:
        out.append(AnnounceWorkingDirectory())
    if flags.report_stale_files:
        out.append(ReportStaleFiles())
    if flags.current_time:
        out.append(AnnounceCurrentTime(timezone=parts.time_zone, precision="hour"))
    if flags.goal:
        out.append(goal_capability(parts))
    if flags.report_tool_errors:
        out.append(ReportToolErrors())
    if flags.handle_deferred_tool_calls:
        out.append(HandleDeferredToolCalls(handler=refuse_deferred))
    if flags.planning:
        out.append(
            Planning(
                guidance=f"{PLANNING_GUIDANCE} {PLAN_ARCHIVE_GUIDANCE}",
                store=parts.plan,
            )
        )
    if flags.tool_search:
        out.append(
            ToolSearch(tools=_deferred, tool_description=TOOL_SEARCH_DESCRIPTION)
        )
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
        sandboxed = [t for t in parts.tools if t.name in parts.code_tools]
        out.append(DirectCodeMode(sandboxed=sandboxed))
        out.append(CodeModeHints())
    if flags.refine_output:
        out.append(RefineOutput(instructions=REFINE_INSTRUCTIONS))
    return out


def _model_capabilities(parts: CapabilityParts) -> list[AbstractCapability[None]]:
    """The capabilities that make model calls of their own, each on the
    model of its job with a meter purpose."""
    flags = parts.flags
    side = parts.side_model
    out: list[AbstractCapability[None]] = []
    if flags.smart_search:
        out.append(SmartSearch(model=side(PURPOSE_SMART_SEARCH)))
    if flags.advisor:
        out.append(
            Advisor(side(PURPOSE_ADVISOR), native=False, max_uses=ADVISOR_MAX_USES)
        )
        out.append(Guidance(ADVISOR_GUIDANCE))
    if flags.file_understanding:
        out.append(
            FileUnderstanding(fallback_subagent_model=side(PURPOSE_FILE_UNDERSTANDING))
        )
    if flags.sub_agents or flags.dynamic_workflow:
        helper = helper_agent(parts)
        limits = UsageLimits(request_limit=HELPER_REQUESTS)
        if flags.sub_agents:
            out.append(Guidance(SUB_AGENT_GUIDANCE))
            # Keep agent_folders unset (no definitions from files): the
            # agent can write its tree, so it could define its own
            # sub-agents. The model menu comes from the checked definition
            # (model_menu), not from files.
            out.append(
                SubAgents(
                    models=dict(parts.sub_models),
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
                instructions=parts.judge_focus,
                on_verdict=parts.on_verdict,
            )
        )
    return out


def native_compaction(limit: int) -> list[AbstractCapability[Any]]:
    """The provider compaction of a turn: the Pydantic AI trigger
    ``CompactionThreshold`` at the effective limit ``limit`` in tokens
    (``code/context.py``), and ``NativeCompaction``. The limit is not a
    share of the window (it also stays below the price tier start), so the
    trigger gets tokens, not a fraction."""
    return [
        CompactionThreshold(tokens=limit),
        NativeCompaction(),
    ]
