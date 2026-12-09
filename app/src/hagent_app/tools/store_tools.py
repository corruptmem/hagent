"""The ``knowledge``, ``memory`` and ``self`` tool groups (design section 8).

Scope rules:

- ``knowledge``: the scope is the set of attached stores, with the access of
  each attachment. A read needs an attachment. A write or a delete needs
  ``read_write`` access. A search passes the attached store IDs only.
- ``memory``: the scope is the agent's own history. The agent ID comes from
  the invocation, never from the arguments. Rule statistics need a rule
  that the agent owns. ``memory.read_turn`` needs a turn that the agent
  owns.
- ``self``: the scope is the agent's own rules, triggers, outputs and
  devices. A change needs an item that the agent owns. Each spec kind
  has a strict model: unknown keys fail. An event trigger on state changes
  must name entities in the read scope. Other event types need the
  ``admin`` level, because events carry data about entities outside the
  scope. No level can subscribe to ``call_service``: its data holds the
  service data of every call, also of the notifications of the app. A time
  trigger is a cron expression, an interval or a one-off time; the
  scheduler store also checks the definition limits (task-15, TASK-160).
  Rule specs have a strict model and scope checks (``pipeline/rules/checks.py``,
  task-13).
  The pipeline tools are in ``tools/pipeline_tools.py`` (task-51.1).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
    model_validator,
)

from hagent_app.agents.definition import Cron, KnowledgeAttachment
from hagent_app.harness.descriptor import Feature, has
from hagent_app.outputs.spec import DeviceSpec, OutputSpec
from hagent_app.tools.base import (
    Args,
    Prepared,
    ShadowAction,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.ha_tools import EntityIds, OutputFile, scope_of
from hagent_app.tools.scope import ScopeDeniedError, check_read
from hagent_app.tools.stores import (
    AgentStateStore,
    HistoryStore,
    KnowledgeStore,
    StateKind,
)
from hagent_app.workspace.files import check_path
from hagent_app.workspace.output import (
    Encoded,
    Format,
    check_output,
    describe_text,
    encode_document,
    encode_rows,
    output_format,
    records,
    redacted,
    write_output,
)

StoreIdArg = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
_PATH_CHARS = re.compile(r"[A-Za-z0-9_\-./ ]{1,255}")


def _safe_path(value: str) -> str:
    """Reject a path that can leave its store: ``.``, ``..`` or empty parts."""
    if not _PATH_CHARS.fullmatch(value):
        msg = "a path uses letters, digits, '_', '-', '.', ' ' and '/' only"
        raise ValueError(msg)
    parts = value.split("/")
    if any(part.strip() in {"", ".", ".."} for part in parts):
        msg = "a path must not have empty, '.' or '..' parts"
        raise ValueError(msg)
    return value


PathArg = Annotated[str, AfterValidator(_safe_path)]
ItemId = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Text = Annotated[str, StringConstraints(max_length=200_000)]
Query = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


async def _output(
    ctx: ToolContext, env: ToolEnv, output_file: str | None, formats: tuple[Format, ...]
) -> None:
    """Check the output file in ``authorize``, after the scope check."""
    await check_output(ctx, env, output_file, formats)


async def _rows_output(  # noqa: PLR0913
    ctx: ToolContext,
    env: ToolEnv,
    output_file: str,
    rows: list[dict[str, Any]],
    *,
    first: tuple[str, ...] = (),
    time_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    fmt = output_format(output_file, ("csv", "json"))
    encoded = encode_rows(rows, fmt, first=first, time_keys=time_keys)
    return await write_output(ctx, env, output_file, encoded)


def _knowledge(env: ToolEnv) -> KnowledgeStore:
    if env.knowledge is None:
        msg = "knowledge stores are not available yet"
        raise ToolUnavailableError(msg)
    return env.knowledge


def _history(env: ToolEnv) -> HistoryStore:
    if env.history is None:
        msg = "history is not available yet"
        raise ToolUnavailableError(msg)
    return env.history


def _agent_state(env: ToolEnv) -> AgentStateStore:
    if env.agent_state is None:
        msg = "rules and triggers are not available yet"
        raise ToolUnavailableError(msg)
    return env.agent_state


# --------------------------------------------------------------- knowledge


def _attachment(
    ctx: ToolContext, store_id: str, *, write: bool = False
) -> KnowledgeAttachment:
    for attachment in ctx.definition.knowledge:
        if attachment.store_id == store_id:
            if write and attachment.access != "read_write":
                raise ScopeDeniedError(
                    "read_only", "the agent has read access only to this store"
                )
            return attachment
    raise ScopeDeniedError("store_not_attached", "the store is not attached")


async def _shadow_store_action(
    ctx: ToolContext, env: ToolEnv, store_id: str
) -> ShadowAction:
    """A shadow write runs on a private store of the agent itself only.

    Design-code-first 16: the agent keeps its own model in shadow mode. A
    shared store with write access is read-only, so that a shadow agent
    cannot change what other agents read.
    """
    owner = await _knowledge(env).private_owner(store_id)
    if owner != ctx.agent.id:
        return "refuse"
    # The default call of a command of the conversation (a dry run) records
    # its own writes too.
    return "record" if ctx.record_own else "run"


class KnowledgeListArgs(Args):
    """Arguments of ``knowledge.list``."""

    store_id: StoreIdArg | None = None
    output_file: OutputFile = None


class KnowledgeList(Tool):
    """List the attached stores, or the content of one attached store."""

    name = "knowledge.list"
    group = "knowledge"
    description = (
        "Without store_id: list your attached knowledge stores. With "
        "store_id: list the files and documents in that store. Give "
        "output_file to write the list to a workspace file."
    )
    args_model = KnowledgeListArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeListArgs
    ) -> Prepared:
        if args.store_id is not None:
            _attachment(ctx, args.store_id)
            await _output(ctx, env, args.output_file, ("csv", "json"))
            return Prepared(
                args.model_dump(), ("items", args.store_id, args.output_file)
            )
        await _output(ctx, env, args.output_file, ("csv", "json"))
        ids = tuple(a.store_id for a in ctx.definition.knowledge)
        return Prepared(args.model_dump(), ("stores", ids, args.output_file))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        kind, value, output_file = prepared.payload
        store = _knowledge(env)
        if kind == "items":
            result = await store.list_items(value)
        else:
            access = {a.store_id: a.access for a in ctx.definition.knowledge}
            stores = await store.describe(value)
            result = [
                {**s, "access": access.get(str(s.get("id")))}
                for s in stores
                if s.get("id") in access
            ]
        if output_file is None:
            return result
        return await _rows_output(
            ctx, env, output_file, records(result), first=("path", "id", "name")
        )


class KnowledgeReadArgs(Args):
    """Arguments of ``knowledge.read``."""

    store_id: StoreIdArg
    path: PathArg
    section: Annotated[str, StringConstraints(max_length=255)] | None = None
    output_file: OutputFile = None


class KnowledgeRead(Tool):
    """Read a file or a document in an attached store.

    With ``output_file``, the tool copies the full content (all parts) to
    the workspace as it is. An uploaded CSV file stays a CSV file.
    """

    name = "knowledge.read"
    group = "knowledge"
    description = (
        "Read a file or document, or one section of it. Give output_file to "
        "copy the full content to a workspace file as it is (for example an "
        "uploaded CSV file) and get only a summary."
    )
    args_model = KnowledgeReadArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeReadArgs
    ) -> Prepared:
        _attachment(ctx, args.store_id)
        await _output(ctx, env, args.output_file, ())
        if args.output_file is not None and args.section is not None:
            raise ScopeDeniedError(
                "invalid_arguments", "output_file copies the whole item; omit section"
            )
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: KnowledgeReadArgs = prepared.payload
        if args.output_file is None:
            return await _knowledge(env).read(args.store_id, args.path, args.section)
        item = await _knowledge(env).read(args.store_id, args.path, None, full=True)
        text = str(item.get("content") or "")
        summary = describe_text(args.output_file, text)
        result = await write_output(
            ctx, env, args.output_file, Encoded(text.encode(), summary)
        )
        result["source"] = {
            "store_id": args.store_id,
            "path": args.path,
            "version": item.get("version"),
        }
        return result


class KnowledgeSearchArgs(Args):
    """Arguments of ``knowledge.search``."""

    query: Query
    store_ids: Annotated[list[StoreIdArg], Field(max_length=100)] | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 10


class KnowledgeSearch(Tool):
    """Search the attached stores."""

    name = "knowledge.search"
    group = "knowledge"
    description = "Search all attached stores, or the stores that you name."
    args_model = KnowledgeSearchArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeSearchArgs
    ) -> Prepared:
        attached = [a.store_id for a in ctx.definition.knowledge]
        if args.store_ids is None:
            ids = tuple(attached)
        else:
            for store_id in args.store_ids:
                _attachment(ctx, store_id)
            ids = tuple(dict.fromkeys(args.store_ids))
        if not ids:
            raise ScopeDeniedError("store_not_attached", "no store is attached")
        return Prepared(args.model_dump(), (ids, args.query, args.limit))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        ids, query, limit = prepared.payload
        return await _knowledge(env).search(ids, query, limit, agent_id=ctx.agent.id)


class KnowledgeWriteArgs(Args):
    """Arguments of ``knowledge.write``."""

    store_id: StoreIdArg
    path: PathArg
    mode: Literal["create", "append", "replace"]
    content: Text
    old_text: Text | None = None
    base_version: Annotated[int, Field(ge=0)] | None = None


class KnowledgeWrite(Tool):
    """Create, append to or change a file in a ``read_write`` store."""

    name = "knowledge.write"
    group = "knowledge"
    description = (
        "Create a file, append to a file, or replace one exact passage "
        "(old_text). Give base_version, the version that you read."
    )
    args_model = KnowledgeWriteArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeWriteArgs
    ) -> Prepared:
        _attachment(ctx, args.store_id, write=True)
        if args.mode == "replace" and not args.old_text:
            raise ScopeDeniedError("invalid_arguments", "replace needs old_text")
        request = args.model_dump(exclude={"content", "old_text"})
        request["content_length"] = len(args.content)
        return Prepared(request, args)

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        args: KnowledgeWriteArgs = prepared.payload
        return await _shadow_store_action(ctx, env, args.store_id)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: KnowledgeWriteArgs = prepared.payload
        return await _knowledge(env).write(
            args.store_id,
            args.path,
            args.mode,
            args.content,
            old_text=args.old_text,
            base_version=args.base_version,
            actor_agent_id=ctx.agent.id,
        )


class KnowledgeDeleteArgs(Args):
    """Arguments of ``knowledge.delete``."""

    store_id: StoreIdArg
    path: PathArg
    base_version: Annotated[int, Field(ge=0)] | None = None


class KnowledgeDelete(Tool):
    """Delete a file in a ``read_write`` store."""

    name = "knowledge.delete"
    group = "knowledge"
    description = "Delete a file. Documents cannot be deleted."
    args_model = KnowledgeDeleteArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeDeleteArgs
    ) -> Prepared:
        _attachment(ctx, args.store_id, write=True)
        return Prepared(args.model_dump(), args)

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        args: KnowledgeDeleteArgs = prepared.payload
        return await _shadow_store_action(ctx, env, args.store_id)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: KnowledgeDeleteArgs = prepared.payload
        await _knowledge(env).delete_file(
            args.store_id,
            args.path,
            base_version=args.base_version,
            actor_agent_id=ctx.agent.id,
        )
        return {"deleted": args.path}


# ------------------------------------------------------------------ memory


class MemorySearchArgs(Args):
    """Arguments of ``memory.search``."""

    query: Query
    kind: Literal["turn", "tool_call", "summary", "update"] | None = None
    source: Annotated[str, StringConstraints(max_length=200)] | None = None
    since: Annotated[str, StringConstraints(max_length=40)] | None = None
    until: Annotated[str, StringConstraints(max_length=40)] | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 10
    output_file: OutputFile = None


class MemorySearch(Tool):
    """Search the agent's own history and conversations, in all epochs."""

    name = "memory.search"
    group = "memory"
    description = (
        "Search your own history and conversations, in all epochs: turns, "
        "tool calls, epoch summaries and update entries. Each hit gives its "
        "kind and its turn_id (open it with memory.read_turn) or its epoch. "
        "Set 'kind' to search one kind only. Give output_file to write the "
        "hits to a workspace file."
    )
    args_model = MemorySearchArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: MemorySearchArgs
    ) -> Prepared:
        await _output(ctx, env, args.output_file, ("csv", "json"))
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: MemorySearchArgs = prepared.payload
        filters = args.model_dump(
            exclude={"query", "limit", "output_file"}, exclude_none=True
        )
        hits = await _history(env).search(ctx.agent.id, args.query, filters, args.limit)
        if args.output_file is None:
            return hits
        return await _rows_output(
            ctx,
            env,
            args.output_file,
            records(hits),
            first=("kind", "turn_id", "epoch", "source", "at"),
            time_keys=("at",),
        )


class ReadTurnArgs(Args):
    """Arguments of ``memory.read_turn``."""

    turn_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
    output_file: OutputFile = None


class MemoryReadTurn(Tool):
    """Read one of the agent's own turns in full.

    The scope is the agent's own history: ``authorize`` reads only the
    owner of the turn, and refuses a turn of another agent (or no turn)
    before ``run`` reads the record.
    """

    name = "memory.read_turn"
    group = "memory"
    description = (
        "Read one of your turns in full: input, result, status, each tool "
        "call with its arguments and result (long results are clipped), and "
        "the services that it called. Get turn IDs from the history entries "
        "or from memory.search. Give output_file (.json) to write the full "
        "turn, with no clipped results, to a workspace file."
    )
    args_model = ReadTurnArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ReadTurnArgs
    ) -> Prepared:
        owner = await _history(env).turn_owner(args.turn_id)
        if owner != ctx.agent.id:
            raise ScopeDeniedError("not_owner", "the turn does not belong to the agent")
        await _output(ctx, env, args.output_file, ("json",))
        return Prepared(args.model_dump(), (args.turn_id, args.output_file))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        turn_id, output_file = prepared.payload
        full = output_file is not None
        record = await _history(env).read_turn(ctx.agent.id, turn_id, full=full)
        if record is None:
            raise ScopeDeniedError("not_owner", "the turn does not belong to the agent")
        if output_file is None:
            return record
        record = redacted(env, record)
        summary = await write_output(ctx, env, output_file, encode_document(record))
        summary["tool_calls"] = len(record.get("tool_calls") or [])
        return summary


class RuleStatsArgs(Args):
    """Arguments of ``memory.rule_stats``."""

    rule_id: ItemId | None = None
    days: Annotated[int, Field(ge=1, le=30)] = 7
    output_file: OutputFile = None


class RuleStats(Tool):
    """Read the statistics of one of the agent's rules, or the coverage.

    Without ``rule_id`` the tool returns the rule coverage of the agent
    over ``days`` days (design section 10.9): the share of the invocations
    that a rule can answer that rules answered, by source and by rule.
    """

    name = "memory.rule_stats"
    group = "memory"
    description = (
        "Read the statistics of one of your rules: live counters, backtests, "
        "trials and shadow runs (matches, agreement rate, cost) for each "
        "version. Without rule_id, read your rule coverage over the last "
        "'days' days (default 7): the share of your invocations that rules "
        "answered, by source (for example schedule) and by rule. Give "
        "output_file (.json) to write the result to a workspace file."
    )
    args_model = RuleStatsArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: RuleStatsArgs
    ) -> Prepared:
        if args.rule_id is not None:
            owner = await _history(env).rule_owner(args.rule_id)
            if owner != ctx.agent.id:
                raise ScopeDeniedError(
                    "not_owner", "the rule does not belong to the agent"
                )
        await _output(ctx, env, args.output_file, ("json",))
        return Prepared(args.model_dump(), (args.rule_id, args.days, args.output_file))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        rule_id, days, output_file = prepared.payload
        if rule_id is None:
            stats = await _history(env).rule_coverage(ctx.agent.id, days)
        else:
            stats = await _history(env).rule_stats(ctx.agent.id, rule_id)
        if output_file is None:
            return stats
        return await write_output(ctx, env, output_file, encode_document(stats))


MAX_EXPORT_DAYS = 366


class ExportInvocationsArgs(Args):
    """Arguments of ``memory.export_invocations``."""

    since: datetime
    until: datetime | None = None
    limit: Annotated[int, Field(ge=1, le=10_000)] = 1000
    output_file: Annotated[str, AfterValidator(check_path)]

    @model_validator(mode="after")
    def _check_range(self) -> ExportInvocationsArgs:
        for value in (self.since, self.until):
            if value is not None and value.tzinfo is None:
                msg = "since and until must include a UTC offset, for example +00:00"
                raise ValueError(msg)
        end = self.until or datetime.now(UTC)
        if end <= self.since:
            msg = "until must be later than since"
            raise ValueError(msg)
        if (end - self.since).days > MAX_EXPORT_DAYS:
            msg = f"the time range is at most {MAX_EXPORT_DAYS} days"
            raise ValueError(msg)
        return self


class ExportInvocations(Tool):
    """Export the agent's own invocation records to a workspace file.

    The scope is the agent's own history: the agent ID comes from the
    invocation, never from the arguments. Test invocations are left out.
    """

    name = "memory.export_invocations"
    group = "memory"
    description = (
        "Export your own invocations in a time range (since, until) to a "
        "workspace file (.csv or .json): source, times, input, result, "
        "status, path, cost in USD and the tool calls. Returns only a "
        "summary. Needs the workspace tool group."
    )
    args_model = ExportInvocationsArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ExportInvocationsArgs
    ) -> Prepared:
        await _output(ctx, env, args.output_file, ("csv", "json"))
        return Prepared(args.model_dump(mode="json"), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: ExportInvocationsArgs = prepared.payload
        rows = await _history(env).invocations(
            ctx.agent.id,
            args.since.astimezone(UTC).isoformat(),
            args.until.astimezone(UTC).isoformat() if args.until else None,
            args.limit,
        )
        summary = await _rows_output(
            ctx,
            env,
            args.output_file,
            records(redacted(env, rows)),
            first=("invocation_id", "source", "created_at", "status"),
            time_keys=("created_at",),
        )
        summary["limit_reached"] = len(rows) >= args.limit
        return summary


# -------------------------------------------------------------------- self

Kind = Literal["rule", "trigger", "output", "device", "schedule", "subscription"]
# The kinds before TASK-160. A call with one fails with ``renamed``.
OLD_KINDS = frozenset({"schedule", "subscription"})
Spec = dict[str, JsonValue]


class _SpecModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


Debounce = Annotated[float, Field(ge=0, le=86400)]

# Event types that no agent can subscribe to, at any level. A call_service
# event carries the full service data of every call, also the notifications
# of the app (task-16 review, M3). TASK-159 removed the approval
# notifications; the rule stays, because the data can still hold secrets.
DENIED_EVENT_TYPES = frozenset({"call_service"})

type SpecCheck = Callable[[ToolContext, ToolEnv, Spec], dict[str, Any]]

# ------------------------------------------------------------- triggers
#
# A trigger (TASK-160) starts an invocation of its agent. Its type is
# ``time`` (a cron expression, an interval or a one-off time) or ``event``
# (HA state changes of named entities, or an HA event type). ``deliver``
# says where the invocation goes: ``code`` (the handle() function of a code
# agent, the handlers of a pipeline agent) or ``conversation`` (an LLM turn
# of the agent). ``instructions`` travels with the invocation.

MAX_TIMER_DELAY = 366 * 86_400
MAX_TRIGGER_DATA_CHARS = 4000
MAX_INSTRUCTIONS_CHARS = 4000
Note = Annotated[str, StringConstraints(max_length=500)]
Instructions = Annotated[
    str, StringConstraints(min_length=1, max_length=MAX_INSTRUCTIONS_CHARS)
]
type Delivery = Literal["code", "conversation"]
DELIVERIES: tuple[Delivery, ...] = ("code", "conversation")
EventType = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")]


def _aware_iso(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as err:
        msg = "at must be an ISO 8601 date and time"
        raise ValueError(msg) from err
    if parsed.tzinfo is None:
        msg = "at must include a UTC offset, for example +00:00"
        raise ValueError(msg)
    return value


def _cron_days(value: str) -> str:
    fields = value.split()
    if fields[2] != "*" and fields[4] != "*":
        msg = "set the day of the month or the day of the week, not both"
        raise ValueError(msg)
    return value


AwareTime = Annotated[str, StringConstraints(max_length=40), AfterValidator(_aware_iso)]
ScheduleCron = Annotated[Cron, AfterValidator(_cron_days)]


class _TriggerSpec(_SpecModel):
    """The fields of each trigger.

    - ``instructions``: text for the receiver. A code delivery gets it as
      ``instructions`` of the invocation; a conversation delivery puts it
      into the wake message of the turn.
    - ``deliver``: ``code`` (the default) or ``conversation``.
    - ``note``: a short label. ``data``: JSON data for the code.
    """

    instructions: Instructions | None = None
    deliver: Delivery = "code"
    note: Note | None = None
    data: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def _check_data(self) -> Self:
        if self.data is not None:
            size = len(json.dumps(self.data, ensure_ascii=False))
            if size > MAX_TRIGGER_DATA_CHARS:
                msg = f"data must be at most {MAX_TRIGGER_DATA_CHARS} characters"
                raise ValueError(msg)
        return self


class TimeTriggerSpec(_TriggerSpec):
    """A time trigger: set exactly one of ``cron`` (a 5-field cron
    expression in the local time zone), ``every_seconds`` (a fixed
    interval), ``delay_seconds`` or ``at`` (a one-off time: the trigger
    fires once and then goes).

    ``review: true`` marks each invocation as a review for handlers that
    match ``data.review`` (task-59): the data gets ``review`` with the
    reason ``schedule``. It needs code delivery: a conversation delivery
    is a review already."""

    type: Literal["time"]
    cron: ScheduleCron | None = None
    every_seconds: Annotated[int, Field(ge=1, le=MAX_TIMER_DELAY)] | None = None
    delay_seconds: Annotated[int, Field(ge=1, le=MAX_TIMER_DELAY)] | None = None
    at: AwareTime | None = None
    review: bool | None = None

    @model_validator(mode="after")
    def _check_time(self) -> Self:
        given = [
            self.cron is not None,
            self.every_seconds is not None,
            self.delay_seconds is not None,
            self.at is not None,
        ]
        if sum(given) != 1:
            msg = "set exactly one of cron, every_seconds, delay_seconds and at"
            raise ValueError(msg)
        if self.review and self.deliver != "code":
            msg = "review applies to code delivery only"
            raise ValueError(msg)
        return self


class EventTriggerSpec(_TriggerSpec):
    """An event trigger: set exactly one of ``entity_ids`` (state changes of
    these exact entities, in the read scope) and ``event_type`` (another HA
    event type, ``admin`` level only). ``include_own_writes`` applies to
    state changes only."""

    type: Literal["event"]
    entity_ids: EntityIds | None = None
    event_type: EventType | None = None
    debounce_seconds: Debounce | None = None
    include_own_writes: bool | None = None

    @model_validator(mode="after")
    def _check_event(self) -> Self:
        if (self.entity_ids is None) == (self.event_type is None):
            msg = "set exactly one of entity_ids and event_type"
            raise ValueError(msg)
        if self.event_type == "state_changed":
            msg = "for state changes set entity_ids, not event_type"
            raise ValueError(msg)
        if self.event_type is not None and self.include_own_writes is not None:
            msg = "include_own_writes applies to entity_ids only"
            raise ValueError(msg)
        return self


def trigger_dump(model: _TriggerSpec) -> dict[str, Any]:
    """The stored form of a checked trigger spec. A state change trigger
    always holds ``include_own_writes``, and a time trigger holds
    ``review`` only when it is true, so that two forms of one trigger
    compare equal."""
    data = model.model_dump(exclude_none=True)
    if data.get("review") is False:
        del data["review"]
    if data.get("type") == "event" and "entity_ids" in data:
        data["include_own_writes"] = bool(data.get("include_own_writes"))
    return data


def time_kind(spec: Mapping[str, Any]) -> Literal["timer", "cron", "interval"]:
    """The kind of a time trigger: a one-off ``timer``, ``cron`` or
    ``interval``."""
    if "cron" in spec:
        return "cron"
    if "every_seconds" in spec:
        return "interval"
    return "timer"


def event_type_of(spec: Mapping[str, Any]) -> str:
    """The HA event type of an event trigger."""
    return str(spec.get("event_type") or "state_changed")


def _trigger_spec(ctx: ToolContext, env: ToolEnv, spec: Spec) -> dict[str, Any]:
    """Check a trigger spec. The scheduler checks the time limits again."""
    kind = spec.get("type")
    model: type[_TriggerSpec]
    if kind == "time":
        model = TimeTriggerSpec
    elif kind == "event":
        model = EventTriggerSpec
        event_type = spec.get("event_type")
        if event_type in DENIED_EVENT_TYPES:
            raise ScopeDeniedError(
                "event_not_permitted",
                f"no agent can subscribe to {event_type} events",
            )
        if event_type is not None and ctx.definition.tools.ha.level != "admin":
            raise ScopeDeniedError(
                "event_not_permitted",
                "only state changes (entity_ids) are permitted below the admin level",
            )
    else:
        raise ScopeDeniedError("invalid_spec", 'spec.type: must be "time" or "event"')
    try:
        checked = model.model_validate(spec)
    except ValidationError as err:
        raise ScopeDeniedError("invalid_spec", _spec_message(err)) from err
    if isinstance(checked, EventTriggerSpec) and checked.entity_ids is not None:
        check_read(scope_of(ctx, env), checked.entity_ids)
    if isinstance(checked, TimeTriggerSpec) and checked.delay_seconds is not None:
        minimum = ctx.definition.scheduling.min_interval_seconds
        if checked.delay_seconds < minimum:
            raise ScopeDeniedError(
                "min_interval",
                f"a one-off trigger must be at least {minimum} seconds in the future",
            )
    return trigger_dump(checked)


def _spec_message(err: ValidationError) -> str:
    parts = []
    for item in err.errors(include_url=False, include_context=False)[:5]:
        loc = ".".join(str(p) for p in item["loc"]) or "spec"
        parts.append(f"spec.{loc}: {item['msg']}")
    return "; ".join(parts)


def _rule_spec(ctx: ToolContext, env: ToolEnv, spec: Spec) -> dict[str, Any]:
    # Imported here: the rules package imports the tools (import cycle).
    from hagent_app.pipeline.rules.checks import check_rule_spec  # noqa: PLC0415

    return check_rule_spec(ctx, env, spec)


def _output_spec(ctx: ToolContext, env: ToolEnv, spec: Spec) -> dict[str, Any]:
    """Check a managed output spec (task-64). Sub-agents have no HA
    entities, so they have no outputs."""
    if ctx.agent.parent_agent_id is not None:
        raise ScopeDeniedError(
            "sub_agent", "a sub-agent has no HA entities, so it has no outputs"
        )
    try:
        checked = OutputSpec.model_validate(spec)
    except ValidationError as err:
        raise ScopeDeniedError("invalid_spec", _spec_message(err)) from err
    return checked.to_data()


def _device_spec(ctx: ToolContext, env: ToolEnv, spec: Spec) -> dict[str, Any]:
    """Check a managed device spec (TASK-137). Sub-agents have no HA
    entities, so they have no devices."""
    if ctx.agent.parent_agent_id is not None:
        raise ScopeDeniedError(
            "sub_agent", "a sub-agent has no HA entities, so it has no devices"
        )
    try:
        checked = DeviceSpec.model_validate(spec)
    except ValidationError as err:
        raise ScopeDeniedError("invalid_spec", _spec_message(err)) from err
    return checked.to_data()


# The seam for the spec kinds. A kind without an entry is not supported yet.
# Rules (task-13): rules/checks.py, checked again before each rule run.
# The scheduler runs the trigger check again before each event delivery.
SPEC_CHECKS: dict[StateKind, SpecCheck] = {
    "trigger": _trigger_spec,
    "rule": _rule_spec,
    "output": _output_spec,
    "device": _device_spec,
}


async def check_spec_skills(
    ctx: ToolContext, env: ToolEnv, kind: StateKind, spec: dict[str, Any]
) -> None:
    """Check the skill references of a model-call handler and the target of
    a sub-agent handler (async part)."""
    if kind != "rule":
        return
    # Imported here: the rules package imports the tools (import cycle).
    from hagent_app.pipeline.rules.checks import (  # noqa: PLC0415
        check_handler_skills,
        check_handler_sub_agent,
        check_output_keys,
    )

    await check_handler_skills(ctx, env, spec)
    await check_handler_sub_agent(ctx, env, spec)
    await check_output_keys(ctx, env, spec)


def require_current_kind(kind: str) -> None:
    """Refuse a kind that TASK-160 renamed. The error names the new kind."""
    if kind in OLD_KINDS:
        raise ScopeDeniedError(
            "renamed",
            f"the kind {kind} is now the kind trigger: a time trigger "
            '(type "time") or an event trigger (type "event")',
        )


def _require_supported(kind: StateKind) -> SpecCheck:
    require_current_kind(kind)
    check = SPEC_CHECKS.get(kind)
    if check is None:
        raise ScopeDeniedError(
            "not_supported",
            f"{kind} specs are not supported yet; the runtime cannot check them",
        )
    return check


async def _check_owner(
    ctx: ToolContext, env: ToolEnv, kind: StateKind, item_id: str
) -> None:
    require_current_kind(kind)
    owner = await _agent_state(env).owner(kind, item_id)
    if owner != ctx.agent.id:
        raise ScopeDeniedError("not_owner", f"the {kind} does not belong to the agent")


class SelfListArgs(Args):
    """Arguments of ``self.list``."""

    kind: Kind


class SelfList(Tool):
    """List the agent's rules, triggers, outputs or devices."""

    name = "self.list"
    group = "self"
    description = (
        "List your rules, triggers (kind trigger, with the next due time), "
        "managed outputs (kind output, with their current values) or managed "
        "devices (kind device)."
    )
    args_model = SelfListArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SelfListArgs
    ) -> Prepared:
        require_current_kind(args.kind)
        return Prepared(args.model_dump(), args.kind)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _agent_state(env).list_items(ctx.agent.id, prepared.payload)


class SelfCreateArgs(Args):
    """Arguments of ``self.create``."""

    kind: Kind
    spec: Spec


# The kinds that agent.toml owns for a code agent.
_DECLARED_KINDS: frozenset[str] = frozenset({"trigger", "output", "device"})


class SelfCreate(Tool):
    """Create a rule, a trigger, an output or a device for the agent."""

    name = "self.create"
    group = "self"
    description = (
        "Create a rule, a trigger, a managed output or a managed device. A "
        "trigger (kind trigger) starts an invocation of you. spec.type is "
        "time (exactly one of cron, every_seconds, delay_seconds or at: a "
        "one-off time with a UTC offset) or event (entity_ids: state changes "
        "of these entities, or event_type: another HA event type, admin "
        "only; optional debounce_seconds and include_own_writes). "
        "spec.deliver is code (the default: your handlers) or conversation "
        "(a turn of your conversation, without the handlers). "
        "spec.instructions is text that the invocation or the turn gets; "
        "optional note and data. A time trigger with code delivery can set "
        "review: true: it marks the invocation as a review for handlers that "
        "match data.review. A rule is a handler of "
        "your pipeline. Its action type sets the handler type: template or "
        "python (a rule handler), decision (a decision-model handler; "
        "action.model names an allowed decision model, else the pipeline "
        "decision model applies), or model (a model-call handler: its own "
        "allowed model, instructions, skills and tools; the model answers or "
        "declines). A python action runs its script "
        "in the code sandbox (needs tools.sandbox): the script reads one JSON "
        "document on stdin (source, inputs, data, context, now) and prints "
        "one JSON document on stdout, the action output. A new rule, and "
        "each self.update of it, starts as draft and never runs. Test it "
        "with self.backtest_rule (coverage and unmatched cases) and "
        "self.test_template, then set it to shadow with "
        "self.set_rule_state to compare it with your live turns without "
        "any effect, then set it to active. A managed output (kind output) "
        "is an HA entity under your device: spec has key (a-z, 0-9, _), "
        "name, platform (sensor or binary_sensor) and optional unit, "
        "device_class, state_class, options (an enum sensor) and icon "
        "(mdi:...) and device (the key of one of your devices; else the "
        "output is on your agent device). Set its value with output.set or "
        "a rule write {output: key, value: template}. A managed device (kind "
        "device) groups outputs in HA: spec has key, name and optional "
        "suggested_area (an HA area ID or name, used when HA creates the "
        "device) and model."
    )
    args_model = SelfCreateArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SelfCreateArgs
    ) -> Prepared:
        require_current_kind(args.kind)
        if (
            has(ctx.agent.definition, Feature.DECLARATIONS)
            and args.kind in _DECLARED_KINDS
        ):
            # agent.toml owns these items: the next reload deletes an item
            # that the file does not declare (design-code-first 6).
            raise ScopeDeniedError(
                "declared_in_agent_toml",
                f"a code agent declares each {args.kind} in agent.toml; "
                "self.create cannot make one",
            )
        spec = _require_supported(args.kind)(ctx, env, args.spec)
        await check_spec_skills(ctx, env, args.kind, spec)
        checked = args.model_copy(update={"spec": spec})
        return Prepared(checked.model_dump(), checked)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SelfCreateArgs = prepared.payload
        return await _agent_state(env).create(ctx.agent.id, args.kind, args.spec)


class SelfUpdateArgs(Args):
    """Arguments of ``self.update``."""

    kind: Kind
    item_id: ItemId
    spec: Spec


class SelfUpdate(Tool):
    """Change one of the agent's rules, triggers, outputs or devices."""

    name = "self.update"
    group = "self"
    description = (
        "Change one of your rules, triggers, managed outputs "
        "or managed devices. The key and the platform of an output and the "
        "key of a device cannot change. Change the device of an output to "
        "move it."
    )
    args_model = SelfUpdateArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SelfUpdateArgs
    ) -> Prepared:
        check = _require_supported(args.kind)
        await _check_owner(ctx, env, args.kind, args.item_id)
        spec = check(ctx, env, args.spec)
        await check_spec_skills(ctx, env, args.kind, spec)
        checked = args.model_copy(update={"spec": spec})
        return Prepared(checked.model_dump(), checked)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SelfUpdateArgs = prepared.payload
        return await _agent_state(env).update(
            ctx.agent.id, args.kind, args.item_id, args.spec
        )


class SelfEnableArgs(Args):
    """Arguments of ``self.set_enabled``."""

    kind: Kind
    item_id: ItemId
    enabled: bool


class SelfEnable(Tool):
    """Turn one of the agent's items on or off."""

    name = "self.set_enabled"
    group = "self"
    description = "Turn one of your rules or triggers on or off."
    args_model = SelfEnableArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SelfEnableArgs
    ) -> Prepared:
        await _check_owner(ctx, env, args.kind, args.item_id)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SelfEnableArgs = prepared.payload
        await _agent_state(env).set_enabled(
            ctx.agent.id, args.kind, args.item_id, args.enabled
        )
        return {"item_id": args.item_id, "enabled": args.enabled}


class SelfDeleteArgs(Args):
    """Arguments of ``self.delete``."""

    kind: Kind
    item_id: ItemId


class SelfDelete(Tool):
    """Delete one of the agent's items."""

    name = "self.delete"
    group = "self"
    description = (
        "Delete one of your rules, triggers, managed outputs "
        "or managed devices. HA removes the entity of a deleted output. A "
        "device that outputs still use cannot be deleted (device_in_use): "
        "move or delete the outputs first."
    )
    args_model = SelfDeleteArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SelfDeleteArgs
    ) -> Prepared:
        await _check_owner(ctx, env, args.kind, args.item_id)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SelfDeleteArgs = prepared.payload
        await _agent_state(env).delete(ctx.agent.id, args.kind, args.item_id)
        return {"deleted": args.item_id}


class ReorderRulesArgs(Args):
    """Arguments of ``self.reorder_rules``."""

    rule_ids: Annotated[list[ItemId], Field(min_length=1, max_length=500)]


class SelfReorderRules(Tool):
    """Set the order in which the router tests the agent's rules."""

    name = "self.reorder_rules"
    group = "self"
    description = (
        "Set the order of your rules. Name each of your rules exactly once. "
        "The router tests rules in this order."
    )
    args_model = ReorderRulesArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ReorderRulesArgs
    ) -> Prepared:
        for rule_id in dict.fromkeys(args.rule_ids):
            await _check_owner(ctx, env, "rule", rule_id)
        return Prepared(args.model_dump(), tuple(args.rule_ids))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        order = await _agent_state(env).reorder_rules(ctx.agent.id, prepared.payload)
        return {"rule_ids": order}


class RollbackRuleArgs(Args):
    """Arguments of ``self.rollback_rule``."""

    rule_id: ItemId
    version: Annotated[int, Field(ge=1)]


class SelfRollbackRule(Tool):
    """Make an older version of one of the agent's rules the current one."""

    name = "self.rollback_rule"
    group = "self"
    description = (
        "Roll one of your rules back to an older version. The state of the "
        "rule does not change. Read the versions with memory.rule_stats."
    )
    args_model = RollbackRuleArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: RollbackRuleArgs
    ) -> Prepared:
        await _check_owner(ctx, env, "rule", args.rule_id)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: RollbackRuleArgs = prepared.payload
        return await _agent_state(env).rollback_rule(
            ctx.agent.id, args.rule_id, args.version
        )


class BacktestRuleArgs(Args):
    """Arguments of ``self.backtest_rule``."""

    rule_id: ItemId
    version: Annotated[int, Field(ge=1)] | None = None
    days: Annotated[int, Field(ge=1, le=30)] | None = None
    limit: Annotated[int, Field(ge=1, le=1000)] | None = None
    live: bool = True


class SelfBacktestRule(Tool):
    """Test one version of one of the agent's rules against its history.

    The backtest writes nothing (design section 10.7). It replays the past
    invocations that an agent turn answered, and compares the rule result
    with the turn result through the agreement template of the rule. A rule
    with a decision action can cost one decision request for each matched
    invocation: ``limit`` sets the most matched invocations. The tool is
    marked as a write, because it costs money and changes the statistics:
    a test invocation records it but does not run it.
    """

    name = "self.backtest_rule"
    group = "self"
    description = (
        "Backtest one of your rules: run a rule version (default: the "
        "current one) against your past invocations of the last 'days' "
        "days (default 7), without writes, and compare each rule result "
        "with your past result through the rule's agreement template. "
        "Returns the agreement rate, the cost, the coverage (cases "
        "considered, matched, answered, declined, and matched/considered), "
        "notable cases, and up to 5 unmatched_samples with the values the "
        "match template saw. A decision "
        "rule can cost one decision request per matched invocation; set "
        "'limit' to cap them, or live=false to replay recorded answers only. "
        "A model-call handler makes one live model run per matched "
        "invocation: it samples at most 'limit' of them (default 20, at most "
        "50), refuses with budget_too_low when your remaining budget cannot "
        "pay them, and reports 'sampled' and 'case_limit'."
    )
    args_model = BacktestRuleArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: BacktestRuleArgs
    ) -> Prepared:
        await _check_owner(ctx, env, "rule", args.rule_id)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: BacktestRuleArgs = prepared.payload
        result = await _agent_state(env).backtest_rule(
            ctx.agent,
            args.rule_id,
            args.model_dump(exclude={"rule_id"}, exclude_none=True),
        )
        return _backtest_summary(result)


class SetRuleStateArgs(Args):
    """Arguments of ``self.set_rule_state``."""

    rule_id: ItemId
    state: Literal["active", "shadow", "off"]


class SelfSetRuleState(Tool):
    """Set the state of one of the agent's rules (design section 10.9).

    ``shadow`` runs the rule on live invocations next to the agent turn,
    with no effect: it never answers and never writes. ``active`` promotes
    the rule: it answers invocations. ``off`` stops it.
    """

    name = "self.set_rule_state"
    group = "self"
    description = (
        "Set the state of one of your rules. 'shadow': the rule runs on "
        "each live invocation that an agent turn answers, but never answers "
        "and never writes; the runtime compares its result with your turn "
        "result through the agreement template (read the figures with "
        "memory.rule_stats). Decision, python and model-call shadow runs count "
        "towards your budget (a model-call handler runs in shadow on the trial "
        "sample rate only); template runs cost nothing. 'active': the rule "
        "answers invocations (promote a shadow rule when it agrees). "
        "'off': the rule stops. self.update returns the rule to draft: "
        "set the new version to shadow again to keep the comparison."
    )
    args_model = SetRuleStateArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SetRuleStateArgs
    ) -> Prepared:
        await _check_owner(ctx, env, "rule", args.rule_id)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SetRuleStateArgs = prepared.payload
        return await _agent_state(env).set_rule_state(
            ctx.agent.id, args.rule_id, args.state
        )


TemplateKind = Literal["match", "action", "result", "agreement"]
# The length limit of a rule template (``rules.templates.MAX_TEMPLATE``).
TemplateText = Annotated[str, StringConstraints(min_length=1, max_length=10_000)]
_TEMPLATE_VARIABLES = frozenset(
    {"source", "inputs", "data", "context", "output", "answers", "result"}
    | {"rule_result", "agent_result"}
)


def _known_variables(value: dict[str, JsonValue] | None) -> dict[str, JsonValue] | None:
    if value is None:
        return None
    unknown = sorted(set(value) - _TEMPLATE_VARIABLES)
    if unknown:
        msg = f"unknown variables: {', '.join(unknown)}"
        raise ValueError(msg)
    return value


class TestTemplateArgs(Args):
    """Arguments of ``self.test_template``."""

    kind: TemplateKind = "match"
    template: TemplateText | None = None
    rule_id: ItemId | None = None
    version: Annotated[int, Field(ge=1)] | None = None
    invocation_id: ItemId | None = None
    variables: Annotated[
        dict[str, JsonValue] | None, AfterValidator(_known_variables)
    ] = None

    @model_validator(mode="after")
    def _check_source(self) -> TestTemplateArgs:
        if self.template is None and self.rule_id is None:
            msg = "give a template, or a rule_id to test one of its templates"
            raise ValueError(msg)
        return self


class SelfTestTemplate(Tool):
    """Render one rule template in the rule template sandbox (design 10.9).

    It writes nothing and calls no other tool. It reads states through the
    agent's scope, as a live rule does, and is bounded in size and time.
    """

    __test__ = False  # not a pytest test class

    name = "self.test_template"
    group = "self"
    description = (
        "Test a rule template (kind: match, action, result or agreement) in "
        "the rule template sandbox, without any effect. Give 'template', or "
        "'rule_id' (and 'version') to test that part of one of your rules. "
        "By default it renders against the current states and input values; "
        "give 'invocation_id' to render against one of your past invocations "
        "as a backtest replays it (recorded inputs, data, context and "
        "agent_result, now() at that time). 'variables' sets or replaces "
        "variables such as output or rule_result. Returns the rendered text "
        "and value (or the error), the variables used and the states of the "
        "entities that the template names."
    )
    args_model = TestTemplateArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: TestTemplateArgs
    ) -> Prepared:
        state = _agent_state(env)
        if args.rule_id is not None:
            await _check_owner(ctx, env, "rule", args.rule_id)
        if args.invocation_id is not None:
            owner = await state.invocation_owner(args.invocation_id)
            if owner != ctx.agent.id:
                raise ScopeDeniedError(
                    "not_owner", "the invocation does not belong to the agent"
                )
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: TestTemplateArgs = prepared.payload
        return await _agent_state(env).test_template(
            ctx.agent, args.model_dump(exclude_none=True)
        )


def _backtest_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    """The backtest for the model: totals, coverage and notable cases.

    - ``coverage``: the cases considered, matched, answered and declined,
      and ``rate`` (matched / considered).
    - ``notable_cases``: at most 20 disagreed, error and skipped cases.
    - ``unmatched_samples``: at most 5 cases with no match, with the values
      that the match template saw (``seen``: source, inputs, data, context
      and the states of the entities that the template names).
    """
    summary = {k: v for k, v in result.items() if k != "cases"}
    all_cases = result.get("cases") or []
    summary["coverage"] = {
        "considered": result.get("candidates", 0),
        "matched": result.get("matched", 0),
        "answered": result.get("answered", 0),
        "declined": result.get("declined", 0),
        "rate": result.get("coverage"),
    }
    cases = [
        {k: v for k, v in c.items() if k != "seen"}
        for c in all_cases
        if c.get("outcome") in {"disagreed", "error", "skipped"}
    ]
    summary["notable_cases"] = cases[:20]
    unmatched = [
        {
            "invocation_id": c.get("invocation_id"),
            "invocation_at": c.get("invocation_at"),
            "seen": c.get("seen"),
        }
        for c in all_cases
        if c.get("outcome") == "no_match" and c.get("seen") is not None
    ]
    summary["unmatched_samples"] = unmatched[:5]
    if result.get("candidates") and not result.get("matched"):
        summary["note"] = (
            "the match template matched no case; read unmatched_samples to "
            "see the values it saw, and test it with self.test_template"
        )
    return summary


STORE_TOOLS: tuple[Tool, ...] = (
    KnowledgeList(),
    KnowledgeRead(),
    KnowledgeSearch(),
    KnowledgeWrite(),
    KnowledgeDelete(),
    MemorySearch(),
    MemoryReadTurn(),
    RuleStats(),
    ExportInvocations(),
    SelfList(),
    SelfCreate(),
    SelfUpdate(),
    SelfEnable(),
    SelfDelete(),
    SelfReorderRules(),
    SelfRollbackRule(),
    SelfBacktestRule(),
    SelfSetRuleState(),
    SelfTestTemplate(),
)
