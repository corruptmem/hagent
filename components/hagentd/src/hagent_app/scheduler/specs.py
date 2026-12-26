"""The checks of the item specs: triggers, outputs and devices.

The scheduler owns the trigger specs: it indexes them, debounces their
events and runs ``SPEC_CHECKS["trigger"]`` again before each event
delivery. The self tools, the manage tools and the code declarations check
a new spec with ``SPEC_CHECKS`` too.
"""

from __future__ import annotations

import json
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

from hagent_app.agents.definition import Cron
from hagent_app.common.inboxes import DEFAULT_INBOX, checked_inbox
from hagent_app.outputs.spec import DeviceSpec
from hagent_app.outputs.spec import parse_spec as parse_output
from hagent_app.tools.base import ToolContext, ToolEnv
from hagent_app.tools.ha_tools import EntityIds, scope_of
from hagent_app.tools.scope import ScopeDeniedError, check_read
from hagent_app.tools.stores import StateKind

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
# says how the invocation reaches the agent: ``code`` (the source
# ``schedule`` or ``event``) or ``conversation`` (the source ``review``).
# ``instructions`` travels with the invocation.

MAX_TIMER_DELAY = 366 * 86_400
MAX_TRIGGER_DATA_CHARS = 4000
MAX_INSTRUCTIONS_CHARS = 4000
Note = Annotated[str, StringConstraints(max_length=500)]
Instructions = Annotated[
    str, StringConstraints(min_length=1, max_length=MAX_INSTRUCTIONS_CHARS)
]
# The limits of the triggers of each agent. The least time between two runs
# of the time triggers of an agent, in seconds; the most triggers of an
# agent; and the least debounce of an event trigger, in seconds.
MIN_INTERVAL_SECONDS = 60
MAX_SCHEDULES = 20
DEBOUNCE_SECONDS = 5.0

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
    - ``inbox``: the inbox of a machine agent that gets the items
      (TASK-266.2). The default is ``default``.
    """

    instructions: Instructions | None = None
    deliver: Delivery = "code"
    note: Note | None = None
    data: dict[str, JsonValue] | None = None
    inbox: Annotated[str, AfterValidator(checked_inbox)] | None = None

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


# The derived events of the radio store (TASK-254.3, ``radio/store.py``).
RADIO_EVENT_KINDS = ("device_new", "device_gone", "identity_seen", "identity_gone")
type RadioEventKind = Literal[
    "device_new", "device_gone", "identity_seen", "identity_gone"
]
# The reasons of ``device_gone`` and ``identity_gone``.
RADIO_GONE_REASONS = ("silent", "cap", "restart")
type RadioGoneReason = Literal["silent", "cap", "restart"]
# The event type of the scheduler index for a radio trigger. It does not
# match ``EventType``, so no HA event type of a spec can take its events.
RADIO_EVENT_TYPE = "hagent.radio"
# The debounce floor of a ``device_new`` or ``device_gone`` trigger without
# an ``identity`` or ``address`` filter. Phones change their random address
# about each 15 minutes, so such a trigger sees a steady stream of events.
RADIO_UNFILTERED_DEBOUNCE_SECONDS = 60.0
# A radio trigger debounces on a quiet period: each event moves its timer.
# A steady stream still gets a delivery after this many debounce periods,
# and after at least ``RADIO_MIN_MAX_WAIT_SECONDS``.
RADIO_MAX_WAIT_FACTOR = 10
RADIO_MIN_MAX_WAIT_SECONDS = 60.0
RadioRef = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]


def _upper(value: str) -> str:
    return value.upper()


# The store keeps each address in upper case.
RadioAddress = Annotated[RadioRef, AfterValidator(_upper)]


def radio_debounce_floor(spec: Mapping[str, Any]) -> float:
    """The debounce floor of a radio trigger: ``device_new`` and
    ``device_gone`` without an ``identity`` or ``address`` filter get
    ``RADIO_UNFILTERED_DEBOUNCE_SECONDS``."""
    kinds = set(spec.get("radio_events") or ())
    if not kinds & {"device_new", "device_gone"}:
        return 0.0
    if spec.get("identity") is not None or spec.get("address") is not None:
        return 0.0
    return RADIO_UNFILTERED_DEBOUNCE_SECONDS


def radio_max_wait(debounce: float) -> float:
    """The longest wait of a radio trigger from its first pending event."""
    return max(debounce * RADIO_MAX_WAIT_FACTOR, RADIO_MIN_MAX_WAIT_SECONDS)


def radio_passes(spec: Mapping[str, Any], data: Mapping[str, Any]) -> bool:
    """True when a radio event passes the filters of a radio trigger.

    ``first`` applies to ``device_new`` only, and ``reasons`` to
    ``device_gone`` and ``identity_gone`` only."""
    kind = data.get("kind")
    if kind not in (spec.get("radio_events") or ()):
        return False
    identity = spec.get("identity")
    if identity is not None and data.get("identity_id") != identity:
        return False
    address = spec.get("address")
    if address is not None and str(data.get("address") or "").upper() != address:
        return False
    if spec.get("first") and kind == "device_new" and not data.get("first"):
        return False
    reasons = spec.get("reasons")
    return not (
        reasons is not None
        and kind in {"device_gone", "identity_gone"}
        and data.get("reason") not in reasons
    )


class EventTriggerSpec(_TriggerSpec):
    """An event trigger: set exactly one of ``entity_ids`` (state changes of
    these exact entities, in the read scope), ``event_type`` (another HA
    event type, ``admin`` level only) and ``radio_events`` (derived events
    of the radio store, the ``radio`` tool group only, TASK-254.3).
    ``include_own_writes`` applies to state changes only.

    The filters of ``radio_events`` (``radio_passes``):

    - ``identity``: the event names this resolved identity ID.
    - ``address``: the event names this address (any case).
    - ``first: true``: a ``device_new`` event passes only for an address
      that the store never heard before. Needs ``device_new`` only.
    - ``reasons``: a ``device_gone`` or ``identity_gone`` event passes only
      with one of these reasons. Needs a gone kind."""

    type: Literal["event"]
    entity_ids: EntityIds | None = None
    event_type: EventType | None = None
    radio_events: (
        Annotated[list[RadioEventKind], Field(min_length=1, max_length=4)] | None
    ) = None
    identity: RadioRef | None = None
    address: RadioAddress | None = None
    first: bool | None = None
    reasons: (
        Annotated[list[RadioGoneReason], Field(min_length=1, max_length=3)] | None
    ) = None
    debounce_seconds: Debounce | None = None
    include_own_writes: bool | None = None

    @model_validator(mode="after")
    def _check_event(self) -> Self:
        given = [
            self.entity_ids is not None,
            self.event_type is not None,
            self.radio_events is not None,
        ]
        if sum(given) != 1:
            msg = "set exactly one of entity_ids, event_type and radio_events"
            raise ValueError(msg)
        radio_filters = (self.identity, self.address, self.first, self.reasons)
        if self.radio_events is None and any(f is not None for f in radio_filters):
            msg = "identity, address, first and reasons apply to radio_events only"
            raise ValueError(msg)
        if self.radio_events is not None:
            self._check_radio(self.radio_events)
            if self.include_own_writes is not None:
                msg = "include_own_writes applies to entity_ids only"
                raise ValueError(msg)
        if self.event_type == "state_changed":
            msg = "for state changes set entity_ids, not event_type"
            raise ValueError(msg)
        if self.event_type is not None and self.include_own_writes is not None:
            msg = "include_own_writes applies to entity_ids only"
            raise ValueError(msg)
        return self

    def _check_radio(self, kinds: list[RadioEventKind]) -> None:
        if len(set(kinds)) != len(kinds):
            msg = "radio_events names a kind twice"
            raise ValueError(msg)
        if self.first is not None and kinds != ["device_new"]:
            msg = "first applies to radio_events [device_new] only"
            raise ValueError(msg)
        if self.reasons is not None:
            if not {"device_gone", "identity_gone"} & set(kinds):
                msg = "reasons applies to device_gone and identity_gone only"
                raise ValueError(msg)
            if len(set(self.reasons)) != len(self.reasons):
                msg = "reasons names a reason twice"
                raise ValueError(msg)


def trigger_dump(model: _TriggerSpec) -> dict[str, Any]:
    """The stored form of a checked trigger spec. A state change trigger
    always holds ``include_own_writes``, a time trigger holds ``review`` only
    when it is true, and a trigger holds ``inbox`` only when it is not
    ``default``, so that two forms of one trigger compare equal."""
    data = model.model_dump(exclude_none=True)
    if data.get("review") is False:
        del data["review"]
    if data.get("inbox") == DEFAULT_INBOX:
        del data["inbox"]
    if data.get("type") == "event" and "entity_ids" in data:
        data["include_own_writes"] = bool(data.get("include_own_writes"))
    return data


def inbox_of(spec: Mapping[str, Any]) -> str:
    """The inbox that gets the items of a trigger."""
    return str(spec.get("inbox") or DEFAULT_INBOX)


def time_kind(spec: Mapping[str, Any]) -> Literal["timer", "cron", "interval"]:
    """The kind of a time trigger: a one-off ``timer``, ``cron`` or
    ``interval``."""
    if "cron" in spec:
        return "cron"
    if "every_seconds" in spec:
        return "interval"
    return "timer"


def event_type_of(spec: Mapping[str, Any]) -> str:
    """The HA event type of an event trigger, or ``RADIO_EVENT_TYPE`` for a
    trigger on radio events."""
    if spec.get("radio_events") is not None:
        return RADIO_EVENT_TYPE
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
    if isinstance(checked, EventTriggerSpec) and checked.radio_events is not None:
        _radio_scope(ctx)
    if isinstance(checked, TimeTriggerSpec) and checked.delay_seconds is not None:
        minimum = MIN_INTERVAL_SECONDS
        if checked.delay_seconds < minimum:
            raise ScopeDeniedError(
                "min_interval",
                f"a one-off trigger must be at least {minimum} seconds in the future",
            )
    return trigger_dump(checked)


def _radio_scope(ctx: ToolContext) -> None:
    if not ctx.definition.tools.radio:
        raise ScopeDeniedError(
            "tool_off", "radio_events needs the radio tool group of the definition"
        )


def check_radio_trigger(ctx: ToolContext, spec: Mapping[str, Any]) -> dict[str, Any]:
    """Check a radio trigger spec, as ``SPEC_CHECKS["trigger"]`` does, with
    no HA services: a radio trigger reads no HA entity. The scheduler runs
    it before each delivery, also while the HA registry is not loaded."""
    if spec.get("type") != "event" or spec.get("radio_events") is None:
        raise ScopeDeniedError("invalid_spec", "not a radio trigger")
    try:
        checked = EventTriggerSpec.model_validate(spec)
    except ValidationError as err:
        raise ScopeDeniedError("invalid_spec", _spec_message(err)) from err
    _radio_scope(ctx)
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
        checked = parse_output(spec)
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


# The checks of the spec kinds that code declarations use. A kind without
# an entry is not supported: TASK-255.3 removed the rule checks with the
# pipeline harness. The scheduler runs the trigger check again before each
# event delivery.
SPEC_CHECKS: dict[StateKind, SpecCheck] = {
    "trigger": _trigger_spec,
    "output": _output_spec,
    "device": _device_spec,
}


def require_current_kind(kind: str) -> None:
    """Refuse a kind that TASK-160 renamed. The error names the new kind."""
    if kind in OLD_KINDS:
        raise ScopeDeniedError(
            "renamed",
            f"the kind {kind} is now the kind trigger: a time trigger "
            '(type "time") or an event trigger (type "event")',
        )
