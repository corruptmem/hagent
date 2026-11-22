"""The ``knowledge``, ``memory`` and ``self`` tool groups (design section 8).

Scope rules:

- ``knowledge``: the scope is the set of attached stores, with the access of
  each attachment. A read needs an attachment. A write or a delete needs
  ``read_write`` access. A search passes the attached store IDs only.
- ``memory``: the scope is the agent's own history. The agent ID comes from
  the invocation, never from the arguments. Rule statistics need a rule
  that the agent owns. ``memory.read_turn`` needs a turn that the agent
  owns.
- ``self``: the scope is the agent's own rules, schedules and
  subscriptions. A change needs an item that the agent owns. Each spec kind
  has a strict model: unknown keys fail. A state subscription must name
  entities in the read scope. Other event types need the ``admin`` level,
  because events carry data about entities outside the scope. No level can
  subscribe to ``call_service``: its data holds the action IDs of approval
  notifications. Schedule specs are a timer or a cron schedule; the
  scheduler store also checks the definition limits (task-15). Rule specs
  have a strict model and scope checks (``rules/checks.py``, task-13).
  The review tools read and move the agent's own next review only
  (task-43).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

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
from hagent_app.tools.base import (
    Args,
    Prepared,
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
    ReviewStore,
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
        msg = "rules, schedules and subscriptions are not available yet"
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

Kind = Literal["rule", "schedule", "subscription"]
Spec = dict[str, JsonValue]


class _SpecModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


Debounce = Annotated[float, Field(ge=0, le=86400)]


class StateSubscriptionSpec(_SpecModel):
    """A subscription to state changes of entities in the read scope."""

    event_type: Literal["state_changed"] = "state_changed"
    entity_ids: EntityIds
    debounce_seconds: Debounce | None = None
    include_own_writes: bool = False


# Event types that no agent can subscribe to, at any level. A call_service
# event carries the full service data of every call, also the action IDs of
# the app's approval notifications. An agent that saw them could send its
# own notification with a real accept action (task-16 review, M3).
DENIED_EVENT_TYPES = frozenset({"call_service"})


class EventSubscriptionSpec(_SpecModel):
    """A subscription to another HA event type (``admin`` only)."""

    event_type: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")]
    debounce_seconds: Debounce | None = None


type SpecCheck = Callable[[ToolContext, ToolEnv, Spec], dict[str, Any]]


def _subscription_spec(ctx: ToolContext, env: ToolEnv, spec: Spec) -> dict[str, Any]:
    event_type = spec.get("event_type", "state_changed")
    model: type[_SpecModel]
    if event_type in DENIED_EVENT_TYPES:
        raise ScopeDeniedError(
            "event_not_permitted",
            f"no agent can subscribe to {event_type} events",
        )
    if event_type == "state_changed":
        model = StateSubscriptionSpec
    elif ctx.definition.tools.ha.level != "admin":
        raise ScopeDeniedError(
            "event_not_permitted",
            "only state subscriptions are permitted below the admin level",
        )
    else:
        model = EventSubscriptionSpec
    try:
        checked = model.model_validate(spec)
    except ValidationError as err:
        raise ScopeDeniedError("invalid_spec", _spec_message(err)) from err
    if isinstance(checked, StateSubscriptionSpec):
        check_read(scope_of(ctx, env), checked.entity_ids)
    return checked.model_dump(exclude_none=True)


# ------------------------------------------------------------- schedules

MAX_TIMER_DELAY = 366 * 86_400
MAX_SCHEDULE_DATA_CHARS = 4000
Note = Annotated[str, StringConstraints(max_length=500)]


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


class _ScheduleSpec(_SpecModel):
    review: bool = False
    note: Note | None = None
    data: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def _check_data(self) -> _ScheduleSpec:
        if self.data is not None:
            size = len(json.dumps(self.data, ensure_ascii=False))
            if size > MAX_SCHEDULE_DATA_CHARS:
                msg = f"data must be at most {MAX_SCHEDULE_DATA_CHARS} characters"
                raise ValueError(msg)
        return self


class TimerScheduleSpec(_ScheduleSpec):
    """A timer: one invocation after ``delay_seconds``, or at ``at``.

    ``review`` makes the invocation an extra review (design section 14).
    ``note`` and ``data`` go to the invocation as caller data.
    """

    type: Literal["timer"]
    delay_seconds: Annotated[int, Field(ge=1, le=MAX_TIMER_DELAY)] | None = None
    at: AwareTime | None = None

    @model_validator(mode="after")
    def _check_time(self) -> TimerScheduleSpec:
        if (self.delay_seconds is None) == (self.at is None):
            msg = "set exactly one of delay_seconds and at"
            raise ValueError(msg)
        return self


class CronScheduleSpec(_ScheduleSpec):
    """A cron schedule: a 5-field cron expression in the local time zone."""

    type: Literal["cron"]
    cron: ScheduleCron


def _schedule_spec(ctx: ToolContext, env: ToolEnv, spec: Spec) -> dict[str, Any]:
    """Check a schedule spec. The store checks the time limits again."""
    kind = spec.get("type")
    model: type[_ScheduleSpec]
    if kind == "timer":
        model = TimerScheduleSpec
    elif kind == "cron":
        model = CronScheduleSpec
    else:
        raise ScopeDeniedError("invalid_spec", 'spec.type: must be "timer" or "cron"')
    try:
        checked = model.model_validate(spec)
    except ValidationError as err:
        raise ScopeDeniedError("invalid_spec", _spec_message(err)) from err
    minimum = ctx.definition.scheduling.min_interval_seconds
    if isinstance(checked, TimerScheduleSpec) and (
        checked.delay_seconds is not None and checked.delay_seconds < minimum
    ):
        raise ScopeDeniedError(
            "min_interval",
            f"a timer must be at least {minimum} seconds in the future",
        )
    return checked.model_dump(exclude_none=True)


def _spec_message(err: ValidationError) -> str:
    parts = []
    for item in err.errors(include_url=False, include_context=False)[:5]:
        loc = ".".join(str(p) for p in item["loc"]) or "spec"
        parts.append(f"spec.{loc}: {item['msg']}")
    return "; ".join(parts)


def _rule_spec(ctx: ToolContext, env: ToolEnv, spec: Spec) -> dict[str, Any]:
    # Imported here: the rules package imports the tools (import cycle).
    from hagent_app.rules.checks import check_rule_spec  # noqa: PLC0415

    return check_rule_spec(ctx, env, spec)


# The seam for the spec kinds. A kind without an entry is not supported yet.
# Rules (task-13): rules/checks.py, checked again before each rule run.
# The scheduler runs the subscription check again before each delivery.
SPEC_CHECKS: dict[StateKind, SpecCheck] = {
    "subscription": _subscription_spec,
    "schedule": _schedule_spec,
    "rule": _rule_spec,
}


def _require_supported(kind: StateKind) -> SpecCheck:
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
    owner = await _agent_state(env).owner(kind, item_id)
    if owner != ctx.agent.id:
        raise ScopeDeniedError("not_owner", f"the {kind} does not belong to the agent")


class SelfListArgs(Args):
    """Arguments of ``self.list``."""

    kind: Kind


class SelfList(Tool):
    """List the agent's rules, schedules or subscriptions."""

    name = "self.list"
    group = "self"
    description = "List your rules, schedules or subscriptions."
    args_model = SelfListArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SelfListArgs
    ) -> Prepared:
        return Prepared(args.model_dump(), args.kind)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _agent_state(env).list_items(ctx.agent.id, prepared.payload)


class SelfCreateArgs(Args):
    """Arguments of ``self.create``."""

    kind: Kind
    spec: Spec


class SelfCreate(Tool):
    """Create a rule, a schedule or a subscription for the agent."""

    name = "self.create"
    group = "self"
    description = (
        "Create a rule, a schedule or a subscription. A rule action has the "
        "type template, decision or python. A python action runs its script "
        "in the code sandbox (needs tools.sandbox): the script reads one JSON "
        "document on stdin (source, inputs, data, context, now) and prints "
        "one JSON document on stdout, the action output. A new rule, and "
        "each self.update of it, starts as draft and never runs. Test it "
        "with self.backtest_rule (coverage and unmatched cases) and "
        "self.test_template, then set it to shadow with "
        "self.set_rule_state to compare it with your live turns without "
        "any effect, then set it to active."
    )
    args_model = SelfCreateArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SelfCreateArgs
    ) -> Prepared:
        spec = _require_supported(args.kind)(ctx, env, args.spec)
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
    """Change one of the agent's rules, schedules or subscriptions."""

    name = "self.update"
    group = "self"
    description = "Change one of your rules, schedules or subscriptions."
    args_model = SelfUpdateArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SelfUpdateArgs
    ) -> Prepared:
        check = _require_supported(args.kind)
        await _check_owner(ctx, env, args.kind, args.item_id)
        spec = check(ctx, env, args.spec)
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
    description = "Turn one of your rules, schedules or subscriptions on or off."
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
    description = "Delete one of your rules, schedules or subscriptions."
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
        "'limit' to cap them, or live=false to replay recorded answers only."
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
        "memory.rule_stats). Decision and python shadow runs count towards "
        "your budget; template runs cost nothing. 'active': the rule "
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


# ------------------------------------------------------------- next review


def _reviews(env: ToolEnv) -> ReviewStore:
    if env.reviews is None:
        msg = "the review schedule is not available yet"
        raise ToolUnavailableError(msg)
    return env.reviews


class GetNextReviewArgs(Args):
    """Arguments of ``self.get_next_review``: none."""


class SelfGetNextReview(Tool):
    """Read the agent's review schedule and its next review."""

    name = "self.get_next_review"
    group = "self"
    description = (
        "Read your review schedule: the mode (cron or flexible), the next "
        "review time, and in flexible mode the interval bounds, the reason "
        "of the next review (default or agent) and its brief."
    )
    args_model = GetNextReviewArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: GetNextReviewArgs
    ) -> Prepared:
        return Prepared({}, None)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _reviews(env).next_review(ctx.agent.id)


class SetNextReviewArgs(Args):
    """Arguments of ``self.set_next_review``.

    Set exactly one of ``delay_seconds`` and ``at``. ``note`` and ``data``
    are the review brief: the next review receives them as caller data.
    """

    delay_seconds: Annotated[int, Field(ge=1, le=MAX_TIMER_DELAY)] | None = None
    at: AwareTime | None = None
    note: Note | None = None
    data: dict[str, JsonValue] | None = None
    out_of_bounds: Literal["clamp", "refuse"] = "clamp"

    @model_validator(mode="after")
    def _check(self) -> SetNextReviewArgs:
        if (self.delay_seconds is None) == (self.at is None):
            msg = "set exactly one of delay_seconds and at"
            raise ValueError(msg)
        if self.data is not None:
            size = len(json.dumps(self.data, ensure_ascii=False))
            if size > MAX_SCHEDULE_DATA_CHARS:
                msg = f"data must be at most {MAX_SCHEDULE_DATA_CHARS} characters"
                raise ValueError(msg)
        return self


class SelfSetNextReview(Tool):
    """Move the agent's next review, with a brief for it (design section 14).

    The scope is the agent's own review schedule: the agent ID comes from
    the invocation. The tool needs review mode ``flexible``: ``authorize``
    refuses it in mode ``cron`` and with reviews off, before any store
    call. The store counts the bounds from now, and clamps or refuses a
    time outside them.
    """

    name = "self.set_next_review"
    group = "self"
    description = (
        "Set your next review (flexible review mode only): a delay in "
        "seconds or a time 'at'. It replaces the pending next review. The "
        "time must be within your min and max review interval from now; "
        "out_of_bounds 'clamp' (default) moves it to the nearest bound, "
        "'refuse' fails. The result says if it was clamped. 'note' and "
        "'data' are the brief that the next review receives. After each "
        "review the next one is due after the default interval again."
    )
    args_model = SetNextReviewArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SetNextReviewArgs
    ) -> Prepared:
        review = ctx.definition.review
        if not review.enabled:
            raise ScopeDeniedError("reviews_off", "the definition turns reviews off")
        if review.mode != "flexible":
            raise ScopeDeniedError(
                "not_flexible",
                "the review mode is cron; use self.create with a review timer",
            )
        return Prepared(args.model_dump(exclude_none=True), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SetNextReviewArgs = prepared.payload
        return await _reviews(env).set_next_review(
            ctx.agent.id,
            delay_seconds=args.delay_seconds,
            at=args.at,
            note=args.note,
            data=args.data,
            out_of_bounds=args.out_of_bounds,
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
    SelfGetNextReview(),
    SelfSetNextReview(),
)
