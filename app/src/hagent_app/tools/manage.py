"""The ``manage`` tool group: read the management data (task-31).

The group gives an agent the read view of the management UI: agent
definitions and their versions, rules, schedules, invocations, history,
knowledge stores, the audit log, cost, the settings and the HA
catalogue. It covers every agent of the installation, so it is a blanket
read scope, as ``admin`` is for HA. It is off by default.

Safety rules:

- The executor refuses each ``manage`` tool for a definition that does not
  turn on the group (``tool_off``), before the tool reads anything.
- The tools read through ``ManageReader`` only. It has no write method and
  holds no definition writer. The app implements it with the service code
  of the management API (``hagent_app.manage``).
- Each result goes through ``ManageReader.redact`` first: it replaces API
  key values, the link secret and old approval action IDs. Settings show the
  masked form of each API key only.
- The audit log records each call (``Tool.audited``).
- Each result is compact: list tools take a capped ``limit``, and
  ``fit`` clips long text and shortens long lists, so that the result stays
  below the tool result limit of an agent turn.

Task-31.2 adds ``manage.read_text`` (a long text in full, page by page)
and the change tools in ``tools/manage_change.py``. TASK-159 retired
``manage.list_approvals`` and ``manage.get_approval``: each call fails with
``tool_removed``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, Any, ClassVar, Literal, Protocol

from pydantic import ConfigDict, Field, StringConstraints

from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError

GROUP = "manage"
# Below the default tool result limit of an agent turn (8000 characters),
# so that the runner never cuts the JSON text of a result.
MAX_RESULT_CHARS = 7000
# The text limits that ``fit`` tries, longest first.
TEXT_LIMITS = (2000, 500, 160)

HexId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
ShortText = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Query = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
Version = Annotated[int, Field(ge=1, le=10**9)]
_PATH_PATTERN = r"^[A-Za-z0-9_\-./ ]{1,255}$"
ItemPath = Annotated[str, StringConstraints(pattern=_PATH_PATTERN)]


def _limit(default: int, high: int) -> Any:
    return Field(default=default, ge=1, le=high)


class ManageReader(Protocol):
    """The read view of the management data. It has no write method.

    A method raises ``StoreError`` for an item that does not exist, and
    ``ToolUnavailableError`` when the service it needs is not running.
    """

    def redact(self, data: Any) -> Any:
        """A copy of the data with each secret value replaced."""
        ...

    async def list_agents(self) -> list[dict[str, Any]]:
        """Every live agent, without its definition."""
        ...

    async def get_agent(self, agent_id: str) -> dict[str, Any]:
        """One agent with its current definition and effective prompts."""
        ...

    async def list_versions(self, agent_id: str) -> list[dict[str, Any]]:
        """The versions of an agent, newest first, without definitions."""
        ...

    async def get_version(self, agent_id: str, version: int) -> dict[str, Any]:
        """One definition version."""
        ...

    async def diff_versions(
        self, agent_id: str, old: int, new: int
    ) -> list[dict[str, Any]]:
        """The changed fields between two versions."""
        ...

    async def definition_text(self, agent_id: str, field: str) -> dict[str, Any]:
        """One text field of the current definition in full, and the version."""
        ...

    async def file_text(self, kind: str, store_id: str, path: str) -> dict[str, Any]:
        """The full text of one store item, and its version. ``kind`` is
        the type of the calling agent, here and in each method for stores:
        a store of another type is refused (TASK-231.6)."""
        ...

    async def list_rules(self, agent_id: str) -> list[dict[str, Any]]:
        """The rules of an agent in order."""
        ...

    async def get_rule(
        self, agent_id: str, rule_id: str, version: int | None
    ) -> dict[str, Any]:
        """A rule with its statistics and the spec of one version."""
        ...

    async def list_backtests(self, agent_id: str, rule_id: str) -> list[dict[str, Any]]:
        """The backtests of a rule, newest first, without cases."""
        ...

    async def get_backtest(self, agent_id: str, backtest_id: str) -> dict[str, Any]:
        """One backtest with its cases."""
        ...

    async def list_trials(self, agent_id: str, rule_id: str) -> list[dict[str, Any]]:
        """The trials of a rule, newest first."""
        ...

    async def triggers(self, agent_id: str | None) -> dict[str, Any]:
        """The triggers, with their last runs and events and their next due
        times (TASK-160)."""
        ...

    async def list_invocations(
        self, filters: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        """Invocations, newest first, with the filters of the inspect API."""
        ...

    async def trace(self, invocation_id: str) -> dict[str, Any]:
        """The full trace of one invocation."""
        ...

    async def search_history(
        self,
        agent_id: str,
        query: str,
        filters: Mapping[str, Any],
        limit: int,
        charge_agent_id: str,
    ) -> list[dict[str, Any]]:
        """Search the history of one agent. The search costs count towards
        ``charge_agent_id``, the agent that searches."""
        ...

    async def read_turn(self, agent_id: str, turn_id: str) -> dict[str, Any]:
        """One turn of an agent in full."""
        ...

    async def list_stores(self, kind: str) -> list[dict[str, Any]]:
        """Every knowledge store of the type, with the agents that attach it."""
        ...

    async def list_items(self, kind: str, store_id: str) -> list[dict[str, Any]]:
        """The files and documents of one store."""
        ...

    async def read_item(
        self, kind: str, store_id: str, path: str, section: str | None
    ) -> dict[str, Any]:
        """One item of a store, or one section of it."""
        ...

    async def search_knowledge(
        self,
        kind: str,
        store_ids: list[str] | None,
        query: str,
        limit: int,
        agent_id: str,
    ) -> list[dict[str, Any]]:
        """Search the named stores, or every store of the type."""
        ...

    async def audit(self, filters: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Audit rows, newest first, with the filters of the inspect API."""
        ...

    async def cost(self, days: int, agent_id: str | None) -> dict[str, Any]:
        """Cost totals by agent, day, path and call type."""
        ...

    async def settings(self) -> dict[str, Any]:
        """The installation settings. API keys show the masked form only."""
        ...

    async def ha_catalog(self) -> dict[str, Any]:
        """The HA catalogue of the management UI."""
        ...


# ------------------------------------------------------------ result size


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _clip_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f" [cut: {len(text) - limit} more characters]"


def _clip_strings(value: Any, limit: int) -> Any:
    """A copy of JSON data with each long string clipped."""
    if isinstance(value, str):
        return _clip_text(value, limit)
    if isinstance(value, Mapping):
        return {str(k): _clip_strings(v, limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip_strings(v, limit) for v in value]
    return value


def _largest_list(value: Any) -> list[Any] | None:
    """The list with the largest JSON text in the data, or ``None``."""
    best: list[Any] | None = None
    best_size = -1
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            if len(item) > 1:
                size = _size(item)
                if size > best_size:
                    best, best_size = item, size
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
    return best


def fit(data: Mapping[str, Any], budget: int = MAX_RESULT_CHARS) -> dict[str, Any]:
    """Make a result fit the budget.

    First clip long strings, with shorter limits in turn. Then cut the
    largest list in half until the result fits. A result that was cut gets
    ``truncated: true``. Use narrower arguments to see the rest.
    """
    out: dict[str, Any] = {}
    for limit in TEXT_LIMITS:
        out = _clip_strings(data, limit)
        if _size(out) <= budget:
            return out
    truncated = False
    while _size(out) > budget:
        items = _largest_list(out)
        if items is None:
            break
        del items[max(1, len(items) // 2) :]
        truncated = True
    if _size(out) > budget:
        return {
            "truncated": True,
            "message": "the result is too large; use narrower arguments",
        }
    if truncated:
        out["truncated"] = True
    return out


def page(items: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    """The first ``limit`` items, the total count and a truncated flag."""
    data: dict[str, Any] = {"items": items[:limit], "total": len(items)}
    if len(items) > limit:
        data["truncated"] = True
    return data


def page_more(items: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    """The first ``limit`` items of a query that read ``limit + 1`` rows.

    It has no total count. ``more: true`` says that older items exist.
    """
    data: dict[str, Any] = {"items": items[:limit]}
    if len(items) > limit:
        data["more"] = True
    return data


# ------------------------------------------------------------------ base


class ManageTool(Tool):
    """The base of the ``manage`` read tools.

    The group is the scope: the executor refuses the tool when the group is
    off. ``authorize`` therefore only keeps the arguments. ``run`` reads
    through ``ManageReader``, then redacts and fits the result.
    """

    group: ClassVar[str] = GROUP
    audited: ClassVar[bool] = True

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Any) -> Prepared:
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        reader = env.manage
        if reader is None:
            msg = "the management data is not available"
            raise ToolUnavailableError(msg)
        data = await self.read(reader, ctx, prepared.payload)
        return fit(reader.redact(data))

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: Any
    ) -> dict[str, Any]:
        """Read the data. Subclasses implement it."""
        raise NotImplementedError


# ----------------------------------------------------------------- agents


class ListArgs(Args):
    """A list with a limit."""

    limit: Annotated[int, _limit(100, 200)] = 100


class AgentArgs(Args):
    """One agent."""

    agent_id: HexId


class AgentListArgs(Args):
    """A list of one agent with a limit."""

    agent_id: HexId
    limit: Annotated[int, _limit(50, 200)] = 50


class ListAgents(ManageTool):
    """List every agent."""

    name = "manage.list_agents"
    description = (
        "List every agent of the installation: ID, name, on or off, current "
        "version and built-in flag. Read one with manage.get_agent."
    )
    args_model = ListArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: ListArgs
    ) -> dict[str, Any]:
        return page(await reader.list_agents(), args.limit)


class GetAgent(ManageTool):
    """Read one agent with its definition."""

    name = "manage.get_agent"
    description = (
        "Read one agent: its current definition, version, private store and "
        "the effective wake-up note (review_prompt: the request of a "
        "conversation trigger without instructions) and summary instructions."
    )
    args_model = AgentArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: AgentArgs
    ) -> dict[str, Any]:
        return await reader.get_agent(args.agent_id)


class ListVersions(ManageTool):
    """List the definition versions of an agent."""

    name = "manage.list_versions"
    description = (
        "List the definition versions of an agent, newest first, with the "
        "change that made each one. Read one with manage.get_version."
    )
    args_model = AgentListArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: AgentListArgs
    ) -> dict[str, Any]:
        return page(await reader.list_versions(args.agent_id), args.limit)


class VersionArgs(Args):
    """One definition version."""

    agent_id: HexId
    version: Version


class GetVersion(ManageTool):
    """Read one definition version."""

    name = "manage.get_version"
    description = "Read one definition version of an agent."
    args_model = VersionArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: VersionArgs
    ) -> dict[str, Any]:
        return await reader.get_version(args.agent_id, args.version)


class DiffArgs(Args):
    """Two definition versions."""

    agent_id: HexId
    from_version: Version
    to_version: Version


class DiffVersions(ManageTool):
    """Compare two definition versions."""

    name = "manage.diff_versions"
    description = (
        "Compare two definition versions of an agent. Each change gives the "
        "field path and its old and new value."
    )
    args_model = DiffArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: DiffArgs
    ) -> dict[str, Any]:
        changes = await reader.diff_versions(
            args.agent_id, args.from_version, args.to_version
        )
        return {"from": args.from_version, "to": args.to_version, "changes": changes}


# Field paths of a definition: names and list indexes, for example
# ``instructions`` or ``outputs.0.description``.
FieldPath = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9_]{1,64}(\.[A-Za-z0-9_]{1,64}){0,7}$")
]
# The longest page of manage.read_text, in characters.
MAX_TEXT_PAGE = 5000


class ReadTextArgs(Args):
    """A page of a long text: a definition field or a store item."""

    agent_id: HexId | None = None
    field: FieldPath | None = None
    store_id: HexId | None = None
    path: ItemPath | None = None
    offset: Annotated[int, Field(ge=0, le=10**9)] = 0
    length: Annotated[int, Field(ge=1, le=MAX_TEXT_PAGE)] = MAX_TEXT_PAGE


class ReadText(ManageTool):
    """Read a long text in full, one page at a time (task-31.2)."""

    name = "manage.read_text"
    description = (
        "Read a long text in full, one page at a time: a text field of an "
        "agent definition (agent_id and field, for example instructions) or "
        "a file of a store (store_id and path). Other read tools clip long "
        "text. Read every page before a change tool writes the text back. "
        "next_offset is null on the last page."
    )
    args_model = ReadTextArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: ReadTextArgs
    ) -> dict[str, Any]:
        if args.agent_id is not None and args.field is not None:
            if args.store_id is not None or args.path is not None:
                raise StoreError("invalid_arguments", _READ_TEXT_SOURCES)
            found = await reader.definition_text(args.agent_id, args.field)
        elif args.store_id is not None and args.path is not None:
            if args.agent_id is not None or args.field is not None:
                raise StoreError("invalid_arguments", _READ_TEXT_SOURCES)
            found = await reader.file_text(
                ctx.agent.definition.kind, args.store_id, args.path
            )
        else:
            raise StoreError("invalid_arguments", _READ_TEXT_SOURCES)
        return {"text": found["text"], "version": found["version"]}

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        reader = env.manage
        if reader is None:
            msg = "the management data is not available"
            raise ToolUnavailableError(msg)
        args: ReadTextArgs = prepared.payload
        found = await self.read(reader, ctx, args)
        text: str = reader.redact(found)["text"]
        # A page never goes through ``fit``: it must not be clipped. It
        # gets shorter until its JSON form fits the result limit.
        length = args.length
        while True:
            chunk = text[args.offset : args.offset + length]
            end = args.offset + len(chunk)
            data = {
                "text": chunk,
                "offset": args.offset,
                "next_offset": end if end < len(text) else None,
                "total_length": len(text),
                "version": found["version"],
            }
            if _size(data) <= MAX_RESULT_CHARS or length <= 1:
                return data
            length //= 2


_READ_TEXT_SOURCES = "give agent_id and field, or store_id and path"


# ------------------------------------------------------------------ rules


class ListRules(ManageTool):
    """List the rules of an agent."""

    name = "manage.list_rules"
    description = (
        "List the rules of an agent in order, with state and current spec. "
        "Read statistics with manage.get_rule."
    )
    args_model = AgentListArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: AgentListArgs
    ) -> dict[str, Any]:
        return page(await reader.list_rules(args.agent_id), args.limit)


class RuleArgs(Args):
    """One rule, and optionally one version."""

    agent_id: HexId
    rule_id: HexId
    version: Version | None = None


class GetRule(ManageTool):
    """Read one rule with its statistics."""

    name = "manage.get_rule"
    description = (
        "Read one rule of an agent: state, the statistics of each version and "
        "the spec of the current version, or of 'version'."
    )
    args_model = RuleArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: RuleArgs
    ) -> dict[str, Any]:
        return await reader.get_rule(args.agent_id, args.rule_id, args.version)


class RuleListArgs(Args):
    """A list of one rule with a limit."""

    agent_id: HexId
    rule_id: HexId
    limit: Annotated[int, _limit(20, 100)] = 20


class ListBacktests(ManageTool):
    """List the backtests of a rule."""

    name = "manage.list_backtests"
    description = (
        "List the backtests of a rule, newest first, without cases. Read one "
        "with manage.get_backtest."
    )
    args_model = RuleListArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: RuleListArgs
    ) -> dict[str, Any]:
        items = await reader.list_backtests(args.agent_id, args.rule_id)
        return page(items, args.limit)


class BacktestArgs(Args):
    """One backtest."""

    agent_id: HexId
    backtest_id: HexId


class GetBacktest(ManageTool):
    """Read one backtest with its cases."""

    name = "manage.get_backtest"
    description = "Read one backtest of an agent with its cases."
    args_model = BacktestArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: BacktestArgs
    ) -> dict[str, Any]:
        return await reader.get_backtest(args.agent_id, args.backtest_id)


class ListTrials(ManageTool):
    """List the trials of a rule."""

    name = "manage.list_trials"
    description = "List the trials of a rule, newest first."
    args_model = RuleListArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: RuleListArgs
    ) -> dict[str, Any]:
        return page(await reader.list_trials(args.agent_id, args.rule_id), args.limit)


# --------------------------------------------------------------- triggers


class OptionalAgentArgs(Args):
    """All agents, or one agent."""

    agent_id: HexId | None = None


class ListTriggers(ManageTool):
    """List the triggers (TASK-160)."""

    name = "manage.list_triggers"
    description = (
        "List the triggers of every agent, or of one agent: the type (time "
        "or event), the spec, the delivery (code or conversation), the "
        "instructions, the last run or event and the next due time."
    )
    args_model = OptionalAgentArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: OptionalAgentArgs
    ) -> dict[str, Any]:
        return await reader.triggers(args.agent_id)


# ------------------------------------------------------------ invocations


class InvocationsArgs(Args):
    """The filters of the invocation list (``docs/api.md``, "Inspect")."""

    agent_id: HexId | None = None
    source: ShortText | None = None
    path: (
        Literal["rule", "agent_turn", "fallback", "code", "conversation", "machine"]
        | None
    ) = None
    status: (
        Literal[
            "queued", "running", "ok", "fallback", "error", "cancelled", "coalesced"
        ]
        | None
    ) = None
    query: ShortText | None = None
    before: ShortText | None = None
    dry_run: bool = False
    limit: Annotated[int, _limit(20, 100)] = 20


class ListInvocations(ManageTool):
    """List invocations with filters."""

    name = "manage.list_invocations"
    description = (
        "List invocations of all agents, newest first. Filter by agent, "
        "source, path, status or a text query. 'before' takes the created_at "
        "value of the last item, for the next page. Read the full trace "
        "with manage.get_trace."
    )
    args_model = InvocationsArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: InvocationsArgs
    ) -> dict[str, Any]:
        filters = args.model_dump(exclude={"limit"})
        # One more than the limit, to know if there are more.
        filters["limit"] = args.limit + 1
        return page_more(await reader.list_invocations(filters), args.limit)


class InvocationArgs(Args):
    """One invocation."""

    invocation_id: HexId


class GetTrace(ManageTool):
    """Read the trace of one invocation."""

    name = "manage.get_trace"
    description = (
        "Read the trace of one invocation: input, path, rule decisions, "
        "agent turns with tool calls, provider calls, cost and result."
    )
    args_model = InvocationArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: InvocationArgs
    ) -> dict[str, Any]:
        return await reader.trace(args.invocation_id)


# ---------------------------------------------------------------- history


class HistoryArgs(Args):
    """A history search of one agent."""

    agent_id: HexId
    query: Query
    kind: Literal["turn", "tool_call", "summary", "update"] | None = None
    source: ShortText | None = None
    since: Annotated[str, StringConstraints(max_length=40)] | None = None
    until: Annotated[str, StringConstraints(max_length=40)] | None = None
    limit: Annotated[int, _limit(10, 50)] = 10


class SearchHistory(ManageTool):
    """Search the history of any agent."""

    name = "manage.search_history"
    description = (
        "Search the history of an agent: turns, tool calls, epoch summaries "
        "and update entries. Open a turn with manage.read_turn."
    )
    args_model = HistoryArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: HistoryArgs
    ) -> dict[str, Any]:
        filters = args.model_dump(
            exclude={"agent_id", "query", "limit"}, exclude_none=True
        )
        hits = await reader.search_history(
            args.agent_id, args.query, filters, args.limit, ctx.agent.id
        )
        return page(hits, args.limit)


class TurnArgs(Args):
    """One turn of one agent."""

    agent_id: HexId
    turn_id: HexId


class ReadTurn(ManageTool):
    """Read one turn of any agent."""

    name = "manage.read_turn"
    description = (
        "Read one turn of an agent in full: input, result, status and each "
        "tool call with its arguments and result."
    )
    args_model = TurnArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: TurnArgs
    ) -> dict[str, Any]:
        return await reader.read_turn(args.agent_id, args.turn_id)


# -------------------------------------------------------------- knowledge


class ListStores(ManageTool):
    """List every knowledge store."""

    name = "manage.list_stores"
    description = (
        "List every knowledge store for agents of your type, with the agents "
        "that attach it. List its items with manage.list_items."
    )
    args_model = ListArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: ListArgs
    ) -> dict[str, Any]:
        return page(await reader.list_stores(ctx.agent.definition.kind), args.limit)


class StoreListArgs(Args):
    """The items of one store."""

    store_id: HexId
    limit: Annotated[int, _limit(100, 500)] = 100


class ListItems(ManageTool):
    """List the items of a store."""

    name = "manage.list_items"
    description = "List the files and documents of a knowledge store of your type."
    args_model = StoreListArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: StoreListArgs
    ) -> dict[str, Any]:
        return page(
            await reader.list_items(ctx.agent.definition.kind, args.store_id),
            args.limit,
        )


class ItemArgs(Args):
    """One item of a store."""

    store_id: HexId
    path: ItemPath
    section: Annotated[str, StringConstraints(max_length=255)] | None = None


class ReadItem(ManageTool):
    """Read one item of a store."""

    name = "manage.read_item"
    description = (
        "Read a file or document of a knowledge store of your type, or one "
        "section of it. Long text is cut; read a section to see more."
    )
    args_model = ItemArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: ItemArgs
    ) -> dict[str, Any]:
        return await reader.read_item(
            ctx.agent.definition.kind, args.store_id, args.path, args.section
        )


class SearchKnowledgeArgs(Args):
    """A search of the knowledge stores."""

    query: Query
    store_ids: Annotated[list[HexId], Field(max_length=100)] | None = None
    limit: Annotated[int, _limit(10, 50)] = 10


class SearchKnowledge(ManageTool):
    """Search the knowledge stores."""

    name = "manage.search_knowledge"
    description = (
        "Search every knowledge store of your type, or the stores that you name."
    )
    args_model = SearchKnowledgeArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: SearchKnowledgeArgs
    ) -> dict[str, Any]:
        hits = await reader.search_knowledge(
            ctx.agent.definition.kind,
            args.store_ids,
            args.query,
            args.limit,
            ctx.agent.id,
        )
        return page(hits, args.limit)


# ------------------------------------------------------------------ audit


class AuditArgs(Args):
    """The filters of the audit log (``docs/api.md``, "Audit log")."""

    agent_id: HexId | None = None
    decision: Literal["allowed", "denied"] | None = None
    tool: ShortText | None = None
    before: Annotated[int, Field(ge=1)] | None = None
    limit: Annotated[int, _limit(20, 100)] = 20


class ReadAudit(ManageTool):
    """Read the audit log."""

    name = "manage.read_audit"
    description = (
        "Read the tool audit log, newest first: changes to HA, denied calls "
        "and manage calls. 'before' takes a row ID, for the next page."
    )
    args_model = AuditArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: AuditArgs
    ) -> dict[str, Any]:
        filters = args.model_dump(exclude={"limit"})
        filters["limit"] = args.limit + 1
        return page_more(await reader.audit(filters), args.limit)


# -------------------------------------------------------------- approvals


class _RemovedArgs(Args):
    """Any arguments: a retired tool refuses each call with its message."""

    model_config = ConfigDict(extra="allow", frozen=True)


APPROVALS_REMOVED = (
    "{name} was removed: the app has no approvals (TASK-159). The audit log "
    "(manage.audit) records each call"
)


class _RemovedApprovalTool(ManageTool):
    """A retired approval read tool: each call fails with ``tool_removed``."""

    args_model = _RemovedArgs

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Any) -> Prepared:
        raise ScopeDeniedError("tool_removed", APPROVALS_REMOVED.format(name=self.name))


class ListApprovals(_RemovedApprovalTool):
    """Retired (TASK-159)."""

    name = "manage.list_approvals"
    description = "Removed. Do not call it: each call fails. Read manage.audit."


class GetApproval(_RemovedApprovalTool):
    """Retired (TASK-159)."""

    name = "manage.get_approval"
    description = "Removed. Do not call it: each call fails. Read manage.audit."


# ------------------------------------------------------------------- cost


class CostArgs(Args):
    """The cost report period."""

    days: Annotated[int, Field(ge=1, le=366)] = 30
    agent_id: HexId | None = None


class CostReport(ManageTool):
    """Read the cost report."""

    name = "manage.cost_report"
    description = (
        "Read the cost totals of the last 'days' days by agent, day, path and "
        "call type, for every agent or for one agent."
    )
    args_model = CostArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: CostArgs
    ) -> dict[str, Any]:
        return await reader.cost(args.days, args.agent_id)


# --------------------------------------------------------------- settings


class NoArgs(Args):
    """No arguments."""


class ReadSettings(ManageTool):
    """Read the installation settings."""

    name = "manage.read_settings"
    description = (
        "Read the installation settings, their defaults and the API key "
        "status. API keys show only a masked hint, never the value."
    )
    args_model = NoArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: NoArgs
    ) -> dict[str, Any]:
        return await reader.settings()


# ----------------------------------------------------------- HA catalogue

CatalogKind = Literal["entities", "devices", "areas", "floors", "labels", "services"]


class CatalogArgs(Args):
    """A part of the HA catalogue, with filters."""

    kind: CatalogKind
    query: ShortText | None = None
    domain: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")] | None = (
        None
    )
    area_id: ShortText | None = None
    limit: Annotated[int, _limit(100, 500)] = 100


def _matches(item: Any, args: CatalogArgs) -> bool:
    if isinstance(item, str):
        domain = item.split(".", 1)[0]
        return (args.domain is None or domain == args.domain) and (
            args.query is None or args.query.lower() in item.lower()
        )
    if not isinstance(item, Mapping):
        return False
    if args.domain is not None and item.get("domain", args.domain) != args.domain:
        return False
    if args.area_id is not None and item.get("area_id") != args.area_id:
        return False
    if args.query is not None:
        text = " ".join(
            str(item.get(k) or "") for k in ("entity_id", "id", "name")
        ).lower()
        return args.query.lower() in text
    return True


class HACatalog(ManageTool):
    """Read the HA catalogue."""

    name = "manage.ha_catalog"
    description = (
        "Read the HA catalogue of the management UI: entities, devices, "
        "areas, floors, labels or services. Filter by a text query, a domain "
        "or an area. It covers all of HA, whatever the ha level of the agent."
    )
    args_model = CatalogArgs

    async def read(
        self, reader: ManageReader, ctx: ToolContext, args: CatalogArgs
    ) -> dict[str, Any]:
        catalog = await reader.ha_catalog()
        items = [i for i in catalog.get(args.kind) or [] if _matches(i, args)]
        data = page(items, args.limit)
        data["stale"] = bool(catalog.get("stale"))
        return data


MANAGE_TOOLS: tuple[Tool, ...] = (
    ListAgents(),
    GetAgent(),
    ListVersions(),
    GetVersion(),
    DiffVersions(),
    ListRules(),
    GetRule(),
    ListBacktests(),
    GetBacktest(),
    ListTrials(),
    ListTriggers(),
    ListInvocations(),
    GetTrace(),
    SearchHistory(),
    ReadTurn(),
    ListStores(),
    ListItems(),
    ReadItem(),
    SearchKnowledge(),
    ReadAudit(),
    ListApprovals(),
    GetApproval(),
    CostReport(),
    ReadSettings(),
    HACatalog(),
    ReadText(),
)
