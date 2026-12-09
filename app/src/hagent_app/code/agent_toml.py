"""The parser of ``agent.toml`` (design-code-first section 6).

``agent.toml`` belongs to the agent. It declares the entry function, the
triggers (TASK-160), the managed outputs and devices (TASK-137), the tools
hidden from the LLM, the index excludes and the declared inputs (TASK-83).
This module checks the form of the file only. ``declarations.py`` checks
it against the core and syncs it.

Terms:

- **Declared ID**: the ID of a trigger in the file, for example ``tick``.
  The code of the agent matches on it.
- **Spec**: the checked JSON form that the current stores keep. A declared
  trigger becomes a ``TimeTriggerSpec`` or an ``EventTriggerSpec``, an
  output an ``OutputSpec``, and a device a ``DeviceSpec``. These are the
  spec models of the ``self`` tools, so one check serves both. An input
  becomes an ``InputSpec`` (``inputs/spec.py``).
- **Old names**: ``[[schedules]]``, ``[[subscriptions]]`` and ``[wake]``
  of the versions before TASK-160. The parser reads them as triggers with
  the same IDs and adds a note (``OLD_NAMES_NOTE``). The repository sync
  rewrites them as ``[[triggers]]`` (``repos/trigger_rewrite.py``).

The parser reads only the copy in the run tree. The copy follows the read
rules of design-code-first 5.4, so a symlink or a hard link never reaches
the parser. The parser also:

- refuses a file larger than ``MAX_FILE_BYTES`` and a file that is not
  UTF-8;
- refuses NaN and infinite numbers, and TOML dates and times: they are not
  JSON;
- refuses a file that nests arrays or tables deeper than ``MAX_DEPTH``
  levels. The check counts the brackets and braces before ``tomllib`` reads
  the text, because ``tomllib`` recurses once for each level;
- builds each message from the location and the error kind, never from the
  input value (``include_input=False``), and clips each location and each
  message.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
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
from hagent_app.agents.runtime import (
    FIELDS as RUNTIME_FIELDS,
)
from hagent_app.agents.runtime import (
    RUNTIME_KEY,
    TABLES,
    check_field,
    field_error,
)
from hagent_app.inputs.spec import parse_spec as parse_input_spec
from hagent_app.outputs.spec import MAX_DEVICES, DeviceSpec, OutputSpec
from hagent_app.repos.render import CORE_KEY, JUDGE_KEY
from hagent_app.repos.runtime_rewrite import old_core, runtime_values
from hagent_app.repos.trigger_rewrite import (
    OLD_NAMES,
    WAKE_EVERY_SECONDS,
    WAKE_ID,
    WAKE_INSTRUCTIONS,
    WAKE_NOTE,
    before_triggers,
    event_id,
    old_names,
)
from hagent_app.tools.store_tools import (
    AwareTime,
    Debounce,
    Delivery,
    EventTriggerSpec,
    EventType,
    Instructions,
    Note,
    TimeTriggerSpec,
    trigger_dump,
)

FILE_NAME = "agent.toml"
# The file holds the core too (TASK-109).
MAX_FILE_BYTES = 256 * 1024
# The most messages that one check keeps, and the most characters of each.
MAX_MESSAGES = 20
MAX_MESSAGE_CHARS = 300
MAX_LOC_CHARS = 200
# The most levels of nested arrays and tables in the file.
MAX_DEPTH = 32
DEFAULT_ENTRY = "agent:handle"
MAX_ITEMS = 1000
MAX_OUTPUTS = 500
# The field of an output table that opts the output out of the required
# outputs (TASK-126): each output is required unless ``required = false``.
REQUIRED_FIELD = "required"
# The field of an output table, and of the ``[freshness]`` table, that sets
# the staleness duration in seconds (TASK-126).
STALE_FIELD = "stale_after_seconds"
DEFAULT_STALE_AFTER = 300
MIN_STALE_AFTER = 10
MAX_STALE_AFTER = 7 * 24 * 3600
# The invocation kinds of the old list form of ``required`` (TASK-108). The
# list form loads as ``required = true``, with a note.
REQUIRED_KINDS = ("event", "schedule", "call", "peer", "input")
_REQUIRED_MSG = "required takes true or false"
_STALE_MSG = (
    f"{STALE_FIELD} takes a whole number of seconds from {MIN_STALE_AFTER} "
    f"to {MAX_STALE_AFTER}"
)
_KINDS_NOTE = (
    "outputs.{key}.required: a list of invocation kinds is no longer "
    "supported. The output is required: write or confirm it within its "
    "staleness duration. Write required = true, or required = false to "
    "make the output optional."
)


def _required(value: Any) -> bool | str:
    """True for a required output, False for an optional one, or a
    message. The old list form of invocation kinds counts as True."""
    if isinstance(value, bool):
        return value
    kinds = isinstance(value, list) and bool(value)
    if kinds and all(isinstance(k, str) and k in REQUIRED_KINDS for k in value):
        return True
    return _REQUIRED_MSG


def _stale_after(value: Any) -> int | str:
    """A staleness duration in seconds, or a message."""
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and MIN_STALE_AFTER <= value <= MAX_STALE_AFTER
    ):
        return value
    return _STALE_MSG


MAX_LIST = 200
# The note of an old ``[goal]`` table (TASK-80.1), which TASK-100 removed:
# the app ignores it. The agent distils its goal from the operator
# instructions with the goal tool.
GOAL_NOTE = (
    "note: the [goal] table is ignored. Distil your goal from the operator "
    "instructions with set_goal, and remove the table"
)
# The note of the old names of TASK-160.
OLD_NAMES_NOTE = (
    "note: [[schedules]], [[subscriptions]] and [wake] are old names. The app "
    "reads them as [[triggers]]. Write each one as a [[triggers]] table: type "
    '= "time" or "event", deliver = "code" or "conversation"'
)

type InvocationForm = Literal["dict", "typed"]

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
Entry = Annotated[
    str,
    StringConstraints(pattern=rf"^{_NAME}(\.{_NAME})*:{_NAME}$", max_length=200),
]
DeclaredId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
# An exact entity ID. A pattern such as ``sensor.room_*`` fails here: the
# scheduler matches each entity ID exactly.
EntityId = Annotated[
    str, StringConstraints(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$", max_length=255)
]
ToolName = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$", max_length=80)
]


def _tree_pattern(value: str) -> str:
    if value.startswith("/") or "\x00" in value or ".." in value.split("/"):
        msg = "a pattern is relative to the tree and has no .. part"
        raise ValueError(msg)
    return value


def _unique(value: list[str]) -> list[str]:
    twice = sorted({v for v in value if value.count(v) > 1})
    if twice:
        msg = f"each entity ID must be unique: {', '.join(twice)}"
        raise ValueError(msg)
    return value


IndexPattern = Annotated[
    str, StringConstraints(min_length=1, max_length=200), AfterValidator(_tree_pattern)
]


@dataclass(frozen=True, slots=True)
class Message:
    """One validation message. ``loc`` is the path in the file. Both parts
    are clipped: ``loc`` to ``MAX_LOC_CHARS``, ``msg`` to
    ``MAX_MESSAGE_CHARS``."""

    loc: str
    msg: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "loc", _clip(self.loc, MAX_LOC_CHARS))
        object.__setattr__(self, "msg", _clip(self.msg, MAX_MESSAGE_CHARS))

    def to_data(self) -> dict[str, str]:
        """The JSON form of an event."""
        return {"loc": self.loc, "msg": self.msg}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Trigger(_Strict):
    """One trigger (TASK-160). ``type`` is ``time`` (exactly one of
    ``cron``, ``every_seconds`` and ``at``) or ``event`` (exactly one of
    ``entities`` and ``event_type``, with ``debounce_seconds``). A time
    trigger with code delivery can set ``review = true``: it marks the
    invocation as a review for handlers that match ``data.review``."""

    id: DeclaredId
    type: Literal["time", "event"]
    cron: Cron | None = None
    every_seconds: int | None = None
    at: AwareTime | None = None
    review: bool | None = None
    entities: (
        Annotated[
            list[EntityId], Field(min_length=1, max_length=50), AfterValidator(_unique)
        ]
        | None
    ) = None
    event_type: EventType | None = None
    debounce_seconds: Debounce | None = None
    include_own_writes: bool | None = None
    instructions: Instructions | None = None
    deliver: Delivery = "code"
    note: Note | None = None
    data: dict[str, JsonValue] | None = None
    enabled: bool = True

    @model_validator(mode="before")
    @classmethod
    def _no_patterns(cls, data: Any) -> Any:
        entities = data.get("entities") if isinstance(data, dict) else None
        if isinstance(entities, list) and any(
            isinstance(e, str) and ("*" in e or "?" in e) for e in entities
        ):
            msg = "entity patterns are not supported: name each entity ID"
            raise ValueError(msg)
        return data

    @model_validator(mode="after")
    def _check_type(self) -> Self:
        time_fields = {"cron": self.cron, "every_seconds": self.every_seconds}
        time_fields["at"] = self.at
        time_fields["review"] = self.review
        event_fields = {
            "entities": self.entities,
            "event_type": self.event_type,
            "debounce_seconds": self.debounce_seconds,
            "include_own_writes": self.include_own_writes,
        }
        other = event_fields if self.type == "time" else time_fields
        wrong = sorted(k for k, v in other.items() if v is not None)
        if wrong:
            article = "a" if self.type == "time" else "an"
            msg = f"{article} {self.type} trigger has no {', '.join(wrong)}"
            raise ValueError(msg)
        if self.event_type == "state_changed":
            msg = "for state changes set entities, not event_type"
            raise ValueError(msg)
        if self.review and self.deliver != "code":
            msg = "review applies to code delivery only"
            raise ValueError(msg)
        return self

    def spec(self) -> dict[str, Any]:
        """The spec of the scheduler (the ``self`` tool form)."""
        fields = self.model_dump(exclude_none=True, exclude={"id", "enabled"})
        if "entities" in fields:
            fields["entity_ids"] = fields.pop("entities")
        model = TimeTriggerSpec if self.type == "time" else EventTriggerSpec
        return trigger_dump(model.model_validate(fields))


class ToolsSection(_Strict):
    """``llm_hidden``: tools that only Python can call. It can only narrow
    the tool set of the core."""

    llm_hidden: Annotated[list[ToolName], Field(max_length=MAX_LIST)] = Field(
        default_factory=list
    )


class IndexSection(_Strict):
    """``exclude``: path patterns that the index skips (TASK-66.10)."""

    exclude: Annotated[list[IndexPattern], Field(max_length=MAX_LIST)] = Field(
        default_factory=list
    )


class FreshnessSection(_Strict):
    """``stale_after_seconds``: the staleness duration of each required
    output that sets no duration of its own (TASK-126)."""

    stale_after_seconds: Annotated[
        int, Field(ge=MIN_STALE_AFTER, le=MAX_STALE_AFTER, strict=True)
    ] = DEFAULT_STALE_AFTER


class AgentToml(_Strict):
    """The form of ``agent.toml``.

    ``invocation`` sets the argument of the entry function: ``dict`` (the
    default) passes the plain JSON object, ``typed`` passes the typed
    ``hagent.Invocation`` of the client library (design-code-first 9.1).
    """

    entry: Entry = DEFAULT_ENTRY
    invocation: Literal["dict", "typed"] = "dict"
    triggers: Annotated[list[Trigger], Field(max_length=MAX_ITEMS)] = Field(
        default_factory=list
    )
    outputs: Annotated[
        dict[str, dict[str, JsonValue]], Field(max_length=MAX_OUTPUTS)
    ] = Field(default_factory=dict)
    tools: ToolsSection = ToolsSection()
    index: IndexSection = IndexSection()
    freshness: FreshnessSection = FreshnessSection()
    inputs: Annotated[
        dict[str, dict[str, JsonValue]], Field(max_length=MAX_OUTPUTS)
    ] = Field(default_factory=dict)
    devices: Annotated[
        dict[str, dict[str, JsonValue]], Field(max_length=MAX_DEVICES)
    ] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_ids(self) -> Self:
        ids = [i.id for i in self.triggers]
        twice = sorted({i for i in ids if ids.count(i) > 1})
        if twice:
            msg = f"each id in triggers must be unique: {', '.join(twice)}"
            raise ValueError(msg)
        return self


@dataclass(frozen=True, slots=True)
class Declarations:
    """A valid ``agent.toml`` in its checked form.

    ``triggers`` maps each declared ID to its spec, ``outputs``, ``inputs``
    and ``devices`` each key to its spec. ``disabled_triggers`` holds the
    IDs with ``enabled = false``. ``sha256`` is the hash of the bytes.
    """

    sha256: str
    entry: str
    invocation: InvocationForm
    triggers: Mapping[str, Mapping[str, Any]]
    outputs: Mapping[str, Mapping[str, Any]]
    llm_hidden: tuple[str, ...]
    index_exclude: tuple[str, ...]
    inputs: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # TASK-126: each output is required, apart from the keys in
    # ``optional_outputs`` (``required = false``). A required output must
    # get a write or a confirmation within its staleness duration: its own
    # ``stale_after_seconds``, else the one of ``[freshness]``.
    optional_outputs: tuple[str, ...] = ()
    stale_after_seconds: int = DEFAULT_STALE_AFTER
    output_stale_after: Mapping[str, int] = field(default_factory=dict)
    # The managed devices (TASK-137). An output names one by key.
    devices: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    disabled_triggers: tuple[str, ...] = ()
    # Notes for the agent about a valid file, for example an ignored table.
    # The stored form leaves them out.
    notes: tuple[str, ...] = field(default=(), compare=False)
    # The runtime settings of ``[runtime]`` (TASK-82.2): the JSON value of
    # each valid field (``agents/runtime.py``). ``runtime_errors`` holds a
    # message for each field that is not valid: the field keeps its last
    # valid value (``code/declarations.py``). The stored form leaves the
    # messages out.
    runtime: Mapping[str, Any] = field(default_factory=dict)
    runtime_errors: tuple[Message, ...] = field(default=(), compare=False)

    @property
    def required_outputs(self) -> dict[str, int]:
        """Each required output key to its staleness duration in seconds."""
        optional = set(self.optional_outputs)
        return {
            key: self.output_stale_after.get(key, self.stale_after_seconds)
            for key in self.outputs
            if key not in optional
        }

    def to_data(self) -> dict[str, Any]:
        """The JSON form that the app stores as the last valid version."""
        return {
            "entry": self.entry,
            "invocation": self.invocation,
            "triggers": {k: dict(v) for k, v in self.triggers.items()},
            "disabled_triggers": list(self.disabled_triggers),
            "outputs": {k: dict(v) for k, v in self.outputs.items()},
            "tools": {"llm_hidden": list(self.llm_hidden)},
            "index": {"exclude": list(self.index_exclude)},
            "inputs": {k: dict(v) for k, v in self.inputs.items()},
            "optional_outputs": list(self.optional_outputs),
            "freshness": {STALE_FIELD: self.stale_after_seconds},
            "output_stale_after": dict(self.output_stale_after),
            "devices": {k: dict(v) for k, v in self.devices.items()},
            RUNTIME_KEY: dict(self.runtime),
        }

    @classmethod
    def from_data(cls, sha256: str, data: Mapping[str, Any]) -> Declarations:
        """The stored form back. The app wrote it, so it is trusted. A form
        from before TASK-126 has no ``optional_outputs``: each output is
        required, with the default duration. Its ``required_outputs`` (the
        invocation kinds of TASK-108) no longer counts. A form from before
        TASK-160 holds ``subscriptions``, ``schedules`` and ``wake``: they
        read as triggers, as the old-name alias reads a file."""
        freshness = data.get("freshness") or {}
        return cls(
            sha256=sha256,
            entry=str(data.get("entry") or DEFAULT_ENTRY),
            invocation="typed" if data.get("invocation") == "typed" else "dict",
            triggers=_stored_triggers(data),
            disabled_triggers=tuple(
                str(k) for k in data.get("disabled_triggers") or ()
            ),
            outputs=dict(data.get("outputs") or {}),
            llm_hidden=tuple((data.get("tools") or {}).get("llm_hidden") or ()),
            index_exclude=tuple((data.get("index") or {}).get("exclude") or ()),
            inputs=dict(data.get("inputs") or {}),
            optional_outputs=tuple(str(k) for k in data.get("optional_outputs") or ()),
            stale_after_seconds=int(freshness.get(STALE_FIELD) or DEFAULT_STALE_AFTER),
            output_stale_after={
                str(k): int(v)
                for k, v in (data.get("output_stale_after") or {}).items()
            },
            devices=dict(data.get("devices") or {}),
            runtime=dict(data.get(RUNTIME_KEY) or {}),
        )


def _stored_triggers(data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The triggers of a stored form, also of one from before TASK-160."""
    if "triggers" in data:
        return {str(k): dict(v) for k, v in (data.get("triggers") or {}).items()}
    found: dict[str, dict[str, Any]] = {}
    for key, spec in (data.get("schedules") or {}).items():
        found[str(key)] = legacy_spec("schedule", spec)
    subscriptions = data.get("subscriptions") or {}
    taken = {*found, *(str(k) for k in subscriptions)}
    for key, spec in subscriptions.items():
        name = str(key) if str(key) not in found else event_id(str(key), taken)
        found[name] = legacy_spec("subscription", spec)
    wake = data.get("wake")
    # Key presence, not a value: the release before TASK-160 stored each
    # key, also empty, and each such agent had a wake (the default 24 h).
    if any(key in data for key in ("subscriptions", "schedules", "wake")):
        time = (
            {"cron": str(wake["cron"])}
            if isinstance(wake, Mapping)
            else {"every_seconds": WAKE_EVERY_SECONDS}
        )
        key = WAKE_ID if WAKE_ID not in found else f"{WAKE_ID}_turn"
        found[key] = {
            "type": "time",
            **time,
            "deliver": "conversation",
            "instructions": WAKE_INSTRUCTIONS,
        }
    return found


def legacy_spec(kind: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """The trigger spec of a stored schedule or subscription spec from
    before TASK-160. A schedule with ``review: true`` keeps code delivery
    and the review mark, so that its invocations still reach the handlers
    with ``data.review``. ``protected`` (the review handover) stays."""
    old = dict(spec)
    if kind == "subscription":
        event_type = old.pop("event_type", "state_changed")
        new: dict[str, Any] = {"type": "event"}
        if event_type != "state_changed":
            new["event_type"] = event_type
        new.update(old)
        new.setdefault("deliver", "code")
        return new
    old.pop("type", None)
    review = bool(old.pop("review", False))
    return {
        "type": "time",
        **old,
        "deliver": "code",
        **({"review": True} if review else {}),
    }


@dataclass(frozen=True, slots=True)
class Invalid:
    """A file that the parser refused. ``sha256`` is ``None`` when the app
    did not read the bytes (a refused or missing file)."""

    sha256: str | None
    messages: tuple[Message, ...]


def sha256(data: bytes) -> str:
    """The SHA-256 of the file bytes."""
    return hashlib.sha256(data).hexdigest()


def _clip(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _loc(parts: tuple[str | int, ...] | list[str | int]) -> str:
    return ".".join(str(p) for p in parts) or FILE_NAME


def messages_of(
    err: ValidationError, prefix: tuple[str | int, ...] = ()
) -> list[Message]:
    """The messages of a validation error, without the input values."""
    return [
        Message(_loc([*prefix, *item["loc"]]), _clip(item["msg"]))
        for item in err.errors(
            include_url=False, include_input=False, include_context=False
        )
    ][:MAX_MESSAGES]


def _too_deep(text: str) -> bool:
    """True when the arrays and tables of ``text`` nest deeper than
    ``MAX_DEPTH``.

    The count skips strings and comments. It counts each ``[`` and ``{`` as
    one level and each ``]`` and ``}`` as the end of one level, so a table
    header such as ``[[schedules]]`` counts as zero. ``tomllib`` recurses
    only for arrays and inline tables, so a file that passes cannot exhaust
    the stack of ``tomllib``. Dotted keys nest tables without a bracket:
    ``_value_too_deep`` checks the parsed value for them.
    """
    depth = 0
    i = 0
    size = len(text)
    while i < size:
        char = text[i]
        if char == "#":
            end = text.find("\n", i)
            i = size if end < 0 else end
            continue
        if char in "\"'":
            quote = text[i : i + 3] if text[i : i + 3] in ('"""', "'''") else char
            i += len(quote)
            while i < size and not text.startswith(quote, i):
                # A basic string can escape its quote; a literal one cannot.
                i += 2 if quote[0] == '"' and text[i] == "\\" else 1
            i += len(quote)
            continue
        if char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif char in "]}":
            depth = max(depth - 1, 0)
        i += 1
    return False


def _value_too_deep(value: Any) -> bool:
    """True when the parsed value nests deeper than ``MAX_DEPTH`` levels.
    The walk uses a list, not recursion."""
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        children: Any
        if isinstance(item, dict):
            children = item.values()
        elif isinstance(item, list):
            children = item
        else:
            continue
        if depth >= MAX_DEPTH:
            return True
        stack.extend((child, depth + 1) for child in children)
    return False


def _no_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        msg = "NaN and infinite numbers are not permitted"
        raise ValueError(msg)
    return value


def _times(value: Any, path: tuple[str | int, ...]) -> list[Message]:
    """A message for each TOML date or time below ``value``."""
    if isinstance(value, dt.date | dt.time):
        return [Message(_loc(path), "dates and times are not permitted; use a string")]
    found: list[Message] = []
    if isinstance(value, dict):
        for key, item in value.items():
            found += _times(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found += _times(item, (*path, index))
    return found


_DEEP = f"the file nests arrays or tables deeper than {MAX_DEPTH} levels"


def parse(data: bytes) -> Declarations | Invalid:  # noqa: PLR0911, PLR0912 - one return for each refusal
    """Check the bytes of ``agent.toml``. Return the declarations or the
    messages."""
    digest = sha256(data)
    if len(data) > MAX_FILE_BYTES:
        return Invalid(
            digest,
            (Message(FILE_NAME, f"the file is larger than {MAX_FILE_BYTES} bytes"),),
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return Invalid(digest, (Message(FILE_NAME, "the file is not UTF-8"),))
    if _too_deep(text):
        return Invalid(digest, (Message(FILE_NAME, _DEEP),))
    try:
        raw = tomllib.loads(text, parse_float=_no_float)
    except tomllib.TOMLDecodeError as err:
        where = f"line {err.lineno}, column {err.colno}"
        return Invalid(digest, (Message(FILE_NAME, _clip(f"{err.msg} ({where})")),))
    except ValueError as err:
        return Invalid(digest, (Message(FILE_NAME, _clip(str(err))),))
    except RecursionError:
        return Invalid(digest, (Message(FILE_NAME, _DEEP),))
    if _value_too_deep(raw):
        return Invalid(digest, (Message(FILE_NAME, _DEEP),))
    try:
        found = _times(raw, ())
        if found:
            return Invalid(digest, tuple(found[:MAX_MESSAGES]))
        # An old [goal] table (TASK-80.1) is ignored with a note (TASK-100).
        notes: tuple[str, ...] = ()
        if "goal" in raw:
            raw = {k: v for k, v in raw.items() if k != "goal"}
            notes = (GOAL_NOTE,)
        # The [core] table is the core of the definition: the app reads it
        # with its own rules, not as declarations. An old [judge] table
        # (TASK-109, removed by TASK-159) is ignored.
        # A file before TASK-160 (its core holds wake_up) keeps the default
        # wake of 24 hours, also with no old name.
        before = before_triggers(raw)
        core = raw.get(CORE_KEY)
        raw = {k: v for k, v in raw.items() if k not in (CORE_KEY, JUDGE_KEY)}
        # TASK-82.2: each field of [runtime] is checked apart. A field that
        # is not valid never makes the file invalid.
        table = raw.pop(RUNTIME_KEY, None)
        runtime: dict[str, Any]
        runtime_errors: tuple[Message, ...]
        if table is None and isinstance(core, dict) and old_core(core):
            # A file before TASK-82.2 that the repository sync did not move
            # yet: its [core] holds the old values. They apply until the
            # sync moves them into [runtime] (repos/runtime_rewrite.py).
            runtime, runtime_errors = runtime_values(core), ()
        else:
            runtime, runtime_errors = runtime_of(table)
        named = any(name in raw for name in OLD_NAMES)
        raw, old = old_names(raw, before)
        if old:
            notes = (*notes, OLD_NAMES_NOTE if named else WAKE_NOTE)
        try:
            model = AgentToml.model_validate(raw)
        except ValidationError as err:
            return Invalid(digest, tuple(messages_of(err)))
        checked = _checked(digest, model)
    except RecursionError:
        return Invalid(digest, (Message(FILE_NAME, _DEEP),))
    if isinstance(checked, Declarations):
        checked = replace(
            checked,
            notes=(*notes, *checked.notes),
            runtime=runtime,
            runtime_errors=runtime_errors,
        )
    return checked


_NOT_A_TABLE = "takes a table"


def runtime_of(table: Any) -> tuple[dict[str, Any], tuple[Message, ...]]:
    """The valid fields of the ``[runtime]`` table and a message for each
    field that is not valid (TASK-82.2). ``None`` (no table) gives no field
    and no message."""
    values: dict[str, Any] = {}
    found: list[Message] = []
    if table is None:
        return values, ()
    if not isinstance(table, dict):
        return values, (Message(RUNTIME_KEY, _NOT_A_TABLE),)
    for name, part in table.items():
        loc = f"{RUNTIME_KEY}.{name}"
        if name not in TABLES:
            found.append(Message(loc, "not a runtime setting"))
            continue
        keys = TABLES[name]
        if not keys:
            # The table is one field (on_failure).
            _runtime_field(name, part, values, found)
            continue
        if not isinstance(part, dict):
            found.append(Message(loc, _NOT_A_TABLE))
            continue
        for key, value in part.items():
            if key not in keys:
                found.append(Message(f"{loc}.{key}", "not a runtime setting"))
                continue
            _runtime_field(f"{name}.{key}", value, values, found)
    ordered = {p: values[p] for p in RUNTIME_FIELDS if p in values}
    return ordered, tuple(found[:MAX_MESSAGES])


def _runtime_field(
    path: str, value: Any, values: dict[str, Any], found: list[Message]
) -> None:
    """Check one runtime field: its value into ``values``, or a message
    into ``found``."""
    try:
        values[path] = check_field(path, value)
    except ValidationError as err:
        found.append(Message(f"{RUNTIME_KEY}.{path}", field_error(err)))


def _checked(digest: str, model: AgentToml) -> Declarations | Invalid:
    """Map the file to the specs. Each spec model checks its part again."""
    found: list[Message] = []
    triggers: dict[str, dict[str, Any]] = {}
    for index, trigger in enumerate(model.triggers):
        try:
            triggers[trigger.id] = trigger.spec()
        except ValidationError as err:
            found += messages_of(err, ("triggers", index))
    devices = _devices_of(model, found)
    outputs = _outputs_of(model, found)
    inputs: dict[str, dict[str, Any]] = {}
    for key, fields in model.inputs.items():
        if "key" in fields:
            found.append(Message(f"inputs.{key}.key", "the table name is the key"))
            continue
        try:
            inputs[key] = parse_input_spec({"key": key, **fields}).to_data()
        except ValidationError as err:
            found += _table_messages("inputs", key, err)
    if found:
        return Invalid(digest, tuple(found[:MAX_MESSAGES]))
    return Declarations(
        sha256=digest,
        entry=model.entry,
        invocation=model.invocation,
        triggers=triggers,
        disabled_triggers=tuple(t.id for t in model.triggers if not t.enabled),
        outputs=outputs.specs,
        llm_hidden=tuple(dict.fromkeys(model.tools.llm_hidden)),
        index_exclude=tuple(dict.fromkeys(model.index.exclude)),
        inputs=inputs,
        optional_outputs=outputs.optional,
        stale_after_seconds=model.freshness.stale_after_seconds,
        output_stale_after=outputs.stale_after,
        devices=devices,
        notes=outputs.notes,
    )


def _devices_of(model: AgentToml, found: list[Message]) -> dict[str, dict[str, Any]]:
    """The device specs of the file (TASK-137). Each message, also one for
    an output that names an undeclared device, goes into ``found``."""
    devices: dict[str, dict[str, Any]] = {}
    for key, fields in model.devices.items():
        if "key" in fields:
            found.append(Message(f"devices.{key}.key", "the table name is the key"))
            continue
        try:
            devices[key] = DeviceSpec.model_validate({"key": key, **fields}).to_data()
        except ValidationError as err:
            found += _table_messages("devices", key, err)
    for key, table in model.outputs.items():
        device = table.get("device")
        if isinstance(device, str) and device not in model.devices:
            found.append(
                Message(
                    f"outputs.{key}.device",
                    f"no [devices.{device}] table declares this device",
                )
            )
    return devices


@dataclass(frozen=True, slots=True)
class _Outputs:
    """The output tables of the file: the HA specs and the fields of the
    app (TASK-126)."""

    specs: dict[str, dict[str, Any]]
    optional: tuple[str, ...]
    stale_after: dict[str, int]
    notes: tuple[str, ...]


def _outputs_of(model: AgentToml, found: list[Message]) -> _Outputs:
    """The output specs, the optional outputs, the staleness durations and
    the notes of the file. Each message goes into ``found``."""
    outputs: dict[str, dict[str, Any]] = {}
    optional: list[str] = []
    stale_after: dict[str, int] = {}
    notes: list[str] = []
    for key, table in model.outputs.items():
        if "key" in table:
            found.append(Message(f"outputs.{key}.key", "the table name is the key"))
            continue
        # ``required`` and ``stale_after_seconds`` belong to the app, not to
        # the HA output: the spec never sees them.
        fields = dict(table)
        if REQUIRED_FIELD in fields:
            value = fields.pop(REQUIRED_FIELD)
            required = _required(value)
            if isinstance(required, str):
                found.append(Message(f"outputs.{key}.{REQUIRED_FIELD}", required))
            elif not required:
                optional.append(key)
            elif isinstance(value, list):
                notes.append(_KINDS_NOTE.format(key=key))
        if STALE_FIELD in fields:
            seconds = _stale_after(fields.pop(STALE_FIELD))
            if isinstance(seconds, str):
                found.append(Message(f"outputs.{key}.{STALE_FIELD}", seconds))
            else:
                stale_after[key] = seconds
        try:
            outputs[key] = OutputSpec.model_validate({"key": key, **fields}).to_data()
        except ValidationError as err:
            # The table name is the key: an error of the key or of the whole
            # spec names the table.
            found += [
                Message(f"outputs.{key}", m.msg)
                if m.loc in {"key", FILE_NAME}
                else Message(f"outputs.{key}.{m.loc}", m.msg)
                for m in messages_of(err)
            ]
    return _Outputs(outputs, tuple(optional), stale_after, tuple(notes))


def _table_messages(section: str, key: str, err: ValidationError) -> list[Message]:
    """The messages of the spec of one table. The table name is the key: an
    error of the key or of the whole spec names the table. The union of the
    input specs adds the platform to each location: the message drops it."""
    found = []
    for m in messages_of(err):
        loc = m.loc
        for platform in ("button", "select", "number", "text", "switch"):
            if loc == platform or loc.startswith(f"{platform}."):
                loc = loc.removeprefix(platform).removeprefix(".") or FILE_NAME
        if loc in {"key", FILE_NAME}:
            found.append(Message(f"{section}.{key}", m.msg))
        else:
            found.append(Message(f"{section}.{key}.{loc}", m.msg))
    return found
