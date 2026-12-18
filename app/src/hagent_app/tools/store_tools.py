"""The ``knowledge`` tool group (design section 8), and the trigger specs
that ``agent.toml`` of a code agent declares.

Scope rules of ``knowledge``: the scope is the set of attached stores,
with the access of each attachment. A read needs an attachment. A write or
a delete needs ``read_write`` access. A search passes the attached store
IDs only.

TASK-255.3 removed the ``memory`` and ``self`` state tools with the
pipeline harness. The trigger specs stay: an event trigger on state
changes must name entities in the read scope, and a time trigger is a cron
expression, an interval or a one-off time.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from datetime import datetime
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
    KnowledgeStore,
    StateKind,
)
from hagent_app.workspace.output import (
    Encoded,
    Format,
    check_output,
    describe_text,
    encode_rows,
    output_format,
    records,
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


def knowledge_of(ctx: ToolContext, env: ToolEnv) -> KnowledgeStore:
    """The stores of the type of the calling agent."""
    if env.knowledge is None:
        msg = "knowledge stores are not available yet"
        raise ToolUnavailableError(msg)
    return env.knowledge.for_kind(ctx.agent.definition.kind)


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
    owner = await knowledge_of(ctx, env).private_owner(store_id)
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
        store = knowledge_of(ctx, env)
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
            return await knowledge_of(ctx, env).read(
                args.store_id, args.path, args.section
            )
        item = await knowledge_of(ctx, env).read(
            args.store_id, args.path, None, full=True
        )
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
        return await knowledge_of(ctx, env).search(
            ids, query, limit, agent_id=ctx.agent.id
        )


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
        return await knowledge_of(ctx, env).write(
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
        await knowledge_of(ctx, env).delete_file(
            args.store_id,
            args.path,
            base_version=args.base_version,
            actor_agent_id=ctx.agent.id,
        )
        return {"deleted": args.path}


# ---------------------------------------------------------------- triggers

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

# HA refuses a subscription to this type without an event filter, and hagent
# has no such filter. It is not in DENIED_EVENT_TYPES: the scheduler skips those
# in silence, and an old trigger with this type must show its problem.
UNFILTERED_EVENT_TYPES = frozenset({"state_reported"})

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
        if event_type is not None and not isinstance(event_type, str):
            raise ScopeDeniedError("invalid_spec", "spec.event_type: must be a text")
        if event_type in UNFILTERED_EVENT_TYPES:
            raise ScopeDeniedError(
                "event_not_permitted",
                f"Home Assistant refuses a subscription to {event_type} events; "
                "use entity_ids for state changes",
            )
        if event_type in DENIED_EVENT_TYPES:
            raise ScopeDeniedError(
                "event_not_permitted",
                f"no agent can subscribe to {event_type} events",
            )
        if event_type is not None and not ctx.definition.tools.ha.admin:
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
        minimum = ctx.agent.effective.scheduling.min_interval_seconds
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


# The checks of the spec kinds that code declarations use. The scheduler
# runs the trigger check again before each event delivery.
SPEC_CHECKS: dict[StateKind, SpecCheck] = {
    "trigger": _trigger_spec,
    "output": _output_spec,
    "device": _device_spec,
}


STORE_TOOLS: tuple[Tool, ...] = (
    KnowledgeList(),
    KnowledgeRead(),
    KnowledgeSearch(),
    KnowledgeWrite(),
    KnowledgeDelete(),
)
