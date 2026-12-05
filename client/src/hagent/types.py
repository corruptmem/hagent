"""The types of the entry function (design-code-first 9.1).

``Invocation`` is a discriminated union on ``kind``: ``EventInvocation``,
``ScheduleInvocation``, ``CallInvocation``, ``PeerInvocation``,
``InputInvocation``, ``OperatorInvocation`` and ``TestInvocation``. A
trigger of ``agent.toml`` (``[[triggers]]``) with ``deliver = "code"``
starts an ``EventInvocation`` (an event trigger) or a
``ScheduleInvocation`` (a time trigger). ``trigger`` gives the trigger,
and ``instructions`` its instructions. With
``invocation = "typed"`` in ``agent.toml``, the entry function gets one of
these values. Without it, the entry function gets the plain JSON object;
``parse_invocation`` gives the typed value::

    from hagent import Invocation, Result


    def handle(invocation: Invocation) -> Result:
        match invocation.kind:
            case "schedule":
                ...
        return Result()
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

type InvocationKind = Literal[
    "event", "schedule", "call", "peer", "input", "operator", "test"
]
type Mode = Literal["live", "test"]


class _Model(BaseModel):
    # The app can add fields in a later version: they stay readable.
    model_config = ConfigDict(extra="allow")


class Commit(_Model):
    """The commit of the run tree."""

    sha: str | None = None
    dirty: bool = False


class _Base(_Model):
    """The fields of each invocation. ``inputs`` holds the current value of
    each declared input of ``agent.toml`` (``[inputs]``), by key. A button
    has no value, so it is not in ``inputs``."""

    id: str
    agent_id: str
    now: str
    mode: Mode
    commit: Commit = Field(default_factory=Commit)
    text: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    caller: dict[str, Any] = Field(default_factory=dict)
    result_schema: dict[str, Any] | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    instructions: str | None = None

    @property
    def trigger(self) -> TriggerRef | None:
        """The trigger that started the invocation, or ``None``."""
        found = self.data.get("trigger")
        return None if found is None else TriggerRef.model_validate(found)


class TriggerRef(_Model):
    """A trigger of ``agent.toml``: ``id`` is its ID in the file, ``type``
    is ``time`` or ``event``, ``deliver`` is ``code`` here. ``due_at`` and
    ``missed_count`` belong to a time trigger; ``missed_count`` counts the
    merged due times.

    The trigger also gives its spec: a time trigger ``cron``,
    ``every_seconds`` or ``at`` (a one-off time), an event trigger
    ``entity_ids`` or ``event_type`` and the effective
    ``debounce_seconds``, and each trigger its ``data``."""

    id: str
    type: str
    deliver: str = "code"
    item_id: str | None = None
    instructions: str | None = None
    note: str | None = None
    due_at: str | None = None
    missed_count: int = 1
    cron: str | None = None
    every_seconds: int | None = None
    at: str | None = None
    entity_ids: list[str] | None = None
    event_type: str | None = None
    debounce_seconds: float | None = None
    data: dict[str, Any] | None = None


class SubscriptionRef(_Model):
    """The event trigger of an event in the form before TASK-160: ``id`` is
    its ID in ``agent.toml``. ``trigger`` gives the same and more."""

    id: str
    event_type: str = "state_changed"
    item_id: str | None = None


class Change(_Model):
    """One state change. ``origin`` is ``agent`` or ``external``.

    ``old_state`` and ``new_state`` each hold ``state``, ``attributes``,
    ``last_changed``, ``last_updated`` and ``last_reported`` (ISO 8601
    texts), as ``ha.get_state`` gives them. ``last_changed`` moves when the
    value changes, ``last_updated`` also on an attribute-only update. When
    HA sends no ``last_reported``, it is ``last_updated``. ``old_state`` is
    ``None`` for a new entity, ``new_state`` for a removed entity.
    A backtest replays stored invocations. One stored before hagent 0.5.38
    has only ``last_changed``, so read the other two times with ``.get()``.
    """

    entity_id: str | None = None
    origin: str | None = None
    own: bool = False
    time: str | None = None
    old_state: dict[str, Any] | None = None
    new_state: dict[str, Any] | None = None


class EventInvocation(_Base):
    """An event trigger fired. ``data`` holds the merged changes."""

    kind: Literal["event"]

    @property
    def subscription(self) -> SubscriptionRef | None:
        """The event trigger in the old form, or ``None``."""
        found = self.data.get("subscription")
        return None if found is None else SubscriptionRef.model_validate(found)

    @property
    def changes(self) -> list[Change]:
        """The merged state changes (an event trigger on entities)."""
        return [Change.model_validate(c) for c in self.data.get("changes") or ()]

    @property
    def events(self) -> list[dict[str, Any]]:
        """The merged events (another event type)."""
        return list(self.data.get("events") or ())


class ScheduleRef(_Model):
    """The time trigger of a schedule invocation in the form before
    TASK-160: ``id`` is its ID in ``agent.toml``, ``type`` is ``cron``,
    ``interval`` or ``timer``. ``trigger`` gives the same and more."""

    id: str
    type: str
    due_at: str
    missed_count: int = 1
    item_id: str | None = None
    cron: str | None = None
    every_seconds: int | None = None
    note: str | None = None


class ScheduleInvocation(_Base):
    """A time trigger fired."""

    kind: Literal["schedule"]

    @property
    def schedule(self) -> ScheduleRef | None:
        """The time trigger in the old form, or ``None``."""
        found = self.data.get("schedule")
        return None if found is None else ScheduleRef.model_validate(found)

    @property
    def schedule_data(self) -> dict[str, JsonValue]:
        """The ``data`` of the time trigger in ``agent.toml``."""
        return dict(self.data.get("data") or {})


class CallInvocation(_Base):
    """A call: ``hagent.invoke``, an AI Task or Assist. ``text`` is the
    request, ``data`` the inputs, ``result_schema`` the expected answer."""

    kind: Literal["call"]


class PeerInvocation(_Base):
    """A message of a peer agent. ``data`` holds the sender block."""

    kind: Literal["peer"]


class OperatorInvocation(_Base):
    """The decision of the operator on a request of the handler code
    (``operator.ask`` before TASK-158, ``operator.request_call`` before
    TASK-159). The app no longer starts this kind: it stays for old handler
    code. ``data.operator`` holds the request ID, the kind
    (``operator_question`` or ``operator_approval``), the status, and the
    question and its answer or the tool call and its result."""

    kind: Literal["operator"]


class InputRef(_Model):
    """The input change of an input invocation.

    ``id`` is the key of the input in ``agent.toml``. ``value`` is the new
    value: ``None`` for a button, true or false for a switch, an option for
    a select, a number for a number and a text for a text. ``user_id`` is
    the HA user who acted, or ``None`` for a change without a user (an
    automation). ``context_id`` is the HA context of the change.
    """

    id: str
    platform: str
    value: Any = None
    user_id: str | None = None
    context_id: str | None = None
    at: str | None = None


class InputInvocation(_Base):
    """A person or an automation changed a declared input in HA."""

    kind: Literal["input"]

    @property
    def input(self) -> InputRef | None:
        """The input change, or ``None``."""
        found = self.data.get("input")
        return None if found is None else InputRef.model_validate(found)


class TestInvocation(_Base):
    """A test run of the conversation or the management UI."""

    kind: Literal["test"]


type Invocation = Annotated[
    EventInvocation
    | ScheduleInvocation
    | CallInvocation
    | PeerInvocation
    | InputInvocation
    | OperatorInvocation
    | TestInvocation,
    Field(discriminator="kind"),
]

_ADAPTER: TypeAdapter[Invocation] = TypeAdapter(Invocation)


def parse_invocation(data: Any) -> Invocation:
    """The typed invocation of the plain JSON object."""
    return _ADAPTER.validate_python(data)


class Result(BaseModel):
    """The result of the entry function. Each field is optional.

    - ``outputs``: values for managed outputs, by key.
    - ``response``: the answer to a ``call`` invocation.
    - ``attention``: a short text for the conversation of the agent, at most
      2000 characters.
    - ``log``: short structured notes for the invocation record.
    """

    model_config = ConfigDict(extra="forbid")

    outputs: dict[str, JsonValue] = Field(default_factory=dict)
    response: JsonValue = None
    attention: str | None = Field(default=None, max_length=2000)
    log: JsonValue = None
