"""The sync of ``agent.toml`` (design-code-first section 6).

At each reload point the code runtime makes a new run tree. Then it:

1. reads ``agent.toml`` from the run tree (``prepare``). The copy of the
   run tree follows the read rules of design-code-first 5.4. A file that
   the copy refused, or a missing file, is not valid: the event names the
   reason only.
2. checks the form (``agent_toml.parse``) and then the core: the scope
   check of each event trigger (the check of the ``self`` tools), the
   scheduling limits (count, minimum interval) of each trigger, the
   outputs limit and the outputs allowlist, the fixed platform of an
   output, the tool names of ``[tools].llm_hidden``, and the declared
   inputs (TASK-83): they count against the outputs limit together with
   the outputs, pass the outputs allowlist, and their link form has at
   most ``MAX_OUTPUTS_BYTES``.
3. starts the worker with the entry function of the valid file. When the
   file is not valid, it uses the entry function of the last valid version.
4. after the worker is ready, applies the difference (``apply``): it
   deletes, then changes, then creates the triggers and the managed
   outputs that differ. A one-off time trigger whose time has passed gets
   no item: it fired, or it can no longer fire. Managed devices (TASK-137) wrap the
   outputs: first it deletes each stray device that no output names, then
   it creates and changes the devices, then it syncs the outputs, and last
   it deletes the other stray devices. So an output never names a device
   that does not exist, and the app never deletes a device in use. The
   diff is against the current stores, so a reload with no change writes
   nothing. The declared inputs have no
   store of their own: the last valid version holds them. After it stores
   a version with changed inputs, the sync tells the inputs component,
   which deletes stale values and publishes the change for the link.

Terms:

- **Last valid version**: the checked form of the last ``agent.toml`` that
  the app applied (table ``code_declarations``).
- **Change lines**: one line for each change, in the form of the update
  entries of the history (``docs/design.md`` section 13.1).

The repository events:

- ``agent_toml_applied``: a new valid version is in force. ``changes``
  holds the change lines.
- ``agent_toml_invalid``: the file is not valid. ``errors`` holds the
  validation messages. The last valid version stays in force. The app
  records one event for each new file hash.
- ``agent_toml_runtime_invalid`` (TASK-82.2): a field of ``[runtime]`` is
  not valid. ``errors`` holds a message for each such field. The field
  keeps its last valid value, and the rest of the file applies. The app
  records one event for each new file hash, and starts one error turn.
- ``agent_toml_runtime_valid`` (TASK-82.2): all fields of ``[runtime]``
  are valid again after an ``agent_toml_runtime_invalid``. A file that
  breaks again later then records a new ``agent_toml_runtime_invalid``,
  also when it has the hash of the earlier bad file.
- ``agent_toml_apply_failed``: a store refused a change after the check
  (for example a parallel change). ``changes`` holds the changes before
  the failure. The next reload point tries again.
- ``library_shadowed``: the run tree holds a top-level ``hagent`` package
  or module. It shadows the client library inside the worker.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, tzinfo
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents import runtime as ceilings
from hagent_app.agents.runtime import FIELDS as RUNTIME_FIELDS
from hagent_app.agents.runtime import RUNTIME_KEY, AgentRuntime
from hagent_app.code import records
from hagent_app.code.agent_toml import (
    DEFAULT_ENTRY,
    FILE_NAME,
    MAX_FILE_BYTES,
    MAX_MESSAGES,
    Declarations,
    Invalid,
    InvocationForm,
    Message,
    parse,
)
from hagent_app.code.contract import AGENT_TOML_FINGERPRINT
from hagent_app.harness.descriptor import Feature, has
from hagent_app.inputs.component import link_size
from hagent_app.tools.base import ToolContext
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.store_tools import SPEC_CHECKS
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition, Guardrails
    from hagent_app.agents.models import Agent
    from hagent_app.code.runtree import RunTree
    from hagent_app.http.events import ChangeEvents
    from hagent_app.outputs.store import DeviceRow, OutputRow
    from hagent_app.scheduler.store import Item
    from hagent_app.storage import Database
    from hagent_app.tools.base import ToolEnv

_LOG = logging.getLogger(__name__)

APPLIED = "agent_toml_applied"
INVALID = "agent_toml_invalid"
APPLY_FAILED = "agent_toml_apply_failed"
RUNTIME_INVALID = "agent_toml_runtime_invalid"
RUNTIME_VALID = "agent_toml_runtime_valid"
SHADOWED = "library_shadowed"
FINGERPRINT = AGENT_TOML_FINGERPRINT
# The scheduler kind of each declared trigger (TASK-160).
TRIGGER = "trigger"
# The change kind of a runtime setting (TASK-82.2).
SETTING = "setting"
# The action of the ``agents`` change event of a new runtime (TASK-82.2).
RUNTIME_ACTION = "runtime"
# A failed scope read is no verdict on the file: the check waits.
# The most characters of the messages of one event.
MAX_ERROR_CHARS = 4000
_NOT_READY = frozenset({"registry_unavailable", "states_unavailable"})


class Scheduler(Protocol):
    """The parts of ``SchedulerComponent`` that the sync uses."""

    def tool_env(self) -> ToolEnv | None: ...

    def check_schedule(self, agent: Agent, spec: Mapping[str, Any]) -> None: ...

    async def agent_items(self, agent_id: str) -> list[Item]: ...

    async def next_conversation(self, agent_id: str) -> datetime | None: ...

    async def create_item(
        self,
        agent_id: str,
        kind: str,
        spec: Mapping[str, Any],
        *,
        declared_id: str | None = None,
        limits: Agent | None = None,
    ) -> dict[str, Any]: ...

    async def update_item(
        self,
        agent_id: str,
        kind: str,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        limits: Agent | None = None,
    ) -> dict[str, Any]: ...

    async def set_item_enabled(
        self, agent_id: str, kind: str, item_id: str, enabled: bool
    ) -> None: ...

    async def delete_item(self, agent_id: str, kind: str, item_id: str) -> None: ...


class Outputs(Protocol):
    """The parts of ``OutputsComponent`` that the sync uses."""

    async def specs(self, agent_id: str) -> dict[str, OutputRow]: ...

    async def device_specs(self, agent_id: str) -> dict[str, DeviceRow]: ...

    async def create(
        self, agent_id: str, kind: Any, spec: Mapping[str, Any]
    ) -> dict[str, Any]: ...

    async def update(
        self, agent_id: str, kind: Any, item_id: str, spec: Mapping[str, Any]
    ) -> dict[str, Any]: ...

    async def delete(self, agent_id: str, kind: Any, item_id: str) -> None: ...


class Inputs(Protocol):
    """The parts of ``InputsComponent`` that the sync uses."""

    async def synced(self, agent_id: str) -> None: ...


# The checks of a definition against outside data (the allowed and known
# models, the cache lifetime table): ``agents.component.DefinitionChecker``.
type DefinitionCheck = Callable[[AgentDefinition], list[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class Plan:
    """The outcome of ``prepare`` for one reload.

    ``entry`` and ``invocation`` start the worker. ``declarations`` is the
    checked new version to apply after the worker is ready, or ``None``.
    ``invalid`` holds the messages of a file that is not valid. ``waiting``
    is True when the core check could not run yet (the HA registry is not
    loaded): the last valid version stays, and no event is recorded.
    """

    entry: str
    invocation: InvocationForm
    declarations: Declarations | None = None
    invalid: Invalid | None = None
    waiting: bool = False
    shadowed: tuple[str, ...] = ()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _msg(loc: str, text: str) -> Message:
    return Message(loc, text[:300])


def get_last_valid(conn: sqlite3.Connection, agent_id: str) -> Declarations | None:
    """The last valid version of an agent, or ``None``."""
    row = conn.execute(
        "SELECT sha256, data FROM code_declarations WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return None if row is None else Declarations.from_data(row[0], json.loads(row[1]))


def _put_last_valid(
    conn: sqlite3.Connection, agent_id: str, decl: Declarations
) -> None:
    conn.execute(
        "INSERT INTO code_declarations (agent_id, sha256, data, applied_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT (agent_id) DO UPDATE SET "
        "sha256 = excluded.sha256, data = excluded.data, "
        "applied_at = excluded.applied_at",
        (agent_id, decl.sha256, json.dumps(decl.to_data(), sort_keys=True), _now()),
    )


def _last_event(
    conn: sqlite3.Connection, agent_id: str, kinds: tuple[str, ...]
) -> tuple[str, dict[str, Any]] | None:
    marks = ", ".join("?" for _ in kinds)
    row = conn.execute(
        f"SELECT kind, detail FROM code_repo_events WHERE agent_id = ? "  # noqa: S608
        f"AND kind IN ({marks}) ORDER BY id DESC LIMIT 1",
        (agent_id, *kinds),
    ).fetchone()
    return None if row is None else (row[0], json.loads(row[1]))


@dataclass(frozen=True, slots=True)
class RunDeclarations:
    """The parts of ``agent.toml`` that a one-off run uses: the entry
    function and the invocation form."""

    entry: str
    invocation: InvocationForm


def _same_outputs_rule(last: Declarations, decl: Declarations) -> bool:
    """True if the stored version has the required outputs of the file.
    A row from before TASK-126 has no optional outputs and no durations: a
    reload of the same file stores the parsed form again (TASK-126)."""
    return (
        last.optional_outputs == decl.optional_outputs
        and last.stale_after_seconds == decl.stale_after_seconds
        and dict(last.output_stale_after) == dict(decl.output_stale_after)
    )


def entry_of(run_tree: RunTree, last: Declarations | None) -> RunDeclarations:
    """The entry function and the invocation form of a one-off run
    (``code/oneoff.py``): the form check of ``agent.toml`` in the run tree,
    else the last valid version, else the defaults. It records
    nothing and applies nothing, so a test run never changes the
    declarations."""
    data = _read(run_tree)
    parsed = data if isinstance(data, Invalid) else parse(data)
    if not isinstance(parsed, Invalid):
        return RunDeclarations(parsed.entry, parsed.invocation)
    if last is not None:
        return RunDeclarations(last.entry, last.invocation)
    return RunDeclarations(DEFAULT_ENTRY, "dict")


def _read(run_tree: RunTree) -> bytes | Invalid:
    """The bytes of ``agent.toml`` in the run tree, or why there are none."""
    for name, reason in run_tree.refused:
        if name == FILE_NAME:
            text = f"the app refused to read the file ({reason})"
            return Invalid(None, (Message(FILE_NAME, text),))
    path = run_tree.code / FILE_NAME
    try:
        # The run tree belongs to the app: the copy wrote this file.
        with path.open("rb") as handle:
            data: bytes = handle.read(MAX_FILE_BYTES + 1)
            return data
    except FileNotFoundError:
        return Invalid(None, (Message(FILE_NAME, "the file is missing"),))


def shadowed_library(run_tree: RunTree) -> tuple[str, ...]:
    """The paths of the run tree that shadow the client library ``hagent``.

    The worker puts ``/code/src`` first on ``sys.path``, so ``import hagent``
    then loads the file of the tree (TASK-66.5 review N3).
    """
    src = run_tree.code / "src"
    found = []
    if (src / "hagent").is_dir():
        found.append("src/hagent/")
    found += [f"src/{p.name}" for p in sorted(src.glob("hagent.*")) if p.is_file()]
    return tuple(found)


def _capped(messages: tuple[Message, ...]) -> list[dict[str, str]]:
    """The JSON form of the messages of one event, at most
    ``MAX_ERROR_CHARS`` characters in total."""
    errors: list[dict[str, str]] = []
    size = 0
    for message in messages[:MAX_MESSAGES]:
        size += len(message.loc) + len(message.msg)
        if size > MAX_ERROR_CHARS:
            errors.append({"loc": FILE_NAME, "msg": "more messages are not shown"})
            break
        errors.append(message.to_data())
    return errors


def _describe(kind: str, spec: Mapping[str, Any]) -> str:
    if kind == SETTING:
        return json.dumps(spec.get("value"), sort_keys=True, ensure_ascii=False)[:200]
    if kind in {"output", "input"}:
        return f"{spec.get('platform')} {spec.get('name')!r}"
    if kind == "device":
        return repr(spec.get("name"))
    if spec.get("type") == "event":
        entities = ", ".join(spec.get("entity_ids") or ())
        text = f"event {spec.get('event_type', 'state_changed')} {entities}".strip()
    elif "every_seconds" in spec:
        text = f"every {spec.get('every_seconds')} s"
    elif "at" in spec:
        text = f"once at {spec.get('at')}"
    else:
        text = f"cron {spec.get('cron')}"
    if spec.get("deliver") == "conversation":
        text += ", to the conversation"
    return text


def _item_detail(kind: str, spec: Mapping[str, Any]) -> dict[str, Any]:
    """The short fields of one change item (TASK-162): a detail text for
    a list row, the type of a trigger, and the watched entities apart."""
    if kind != TRIGGER:
        return {"detail": _describe(kind, spec)}
    found: dict[str, Any] = {"trigger_type": spec.get("type") or "time"}
    if spec.get("type") == "event":
        entities = [str(e) for e in spec.get("entity_ids") or ()]
        event = str(spec.get("event_type", "state_changed"))
        what = "state changes" if event == "state_changed" else f"{event} events"
        text = f"{what} of {len(entities)} entities" if entities else what
        found["entity_ids"] = entities
    elif "every_seconds" in spec:
        text = f"every {spec.get('every_seconds')} s"
    elif "at" in spec:
        text = f"once at {spec.get('at')}"
    else:
        text = f"cron {spec.get('cron')}"
    if spec.get("deliver") == "conversation":
        text += ", to the conversation"
    found["detail"] = text
    return found


class ChangeLines(list[str]):
    """The change lines of one apply, and the same changes as items.

    A line is the text of the update entry of the prompt (``- trigger
    added: wake (cron 0 * * * *)``). An item (TASK-162) holds the same
    change as fields for the chat: ``op``, ``kind``, ``name``, and for an
    added or changed entry ``detail``, plus ``trigger_type`` and
    ``entity_ids`` for a trigger.
    """

    def __init__(self) -> None:
        super().__init__()
        self.items: list[dict[str, Any]] = []

    def add(
        self, kind: str, op: str, name: str, spec: Mapping[str, Any] | None = None
    ) -> None:
        """Add one change: its line and its item."""
        line = f"- {kind} {op}: {name}"
        item: dict[str, Any] = {"op": op, "kind": kind, "name": name}
        if spec is not None:
            line += f" ({_describe(kind, spec)})"
            item.update(_item_detail(kind, spec))
        self.append(line)
        self.items.append(item)


def _passed(spec: Mapping[str, Any], now: datetime) -> bool:
    """True for a one-off time trigger whose time has passed."""
    at = spec.get("at")
    if spec.get("type") != "time" or not isinstance(at, str):
        return False
    return datetime.fromisoformat(at) <= now


class DeclarationSync:
    """Checks and applies the ``agent.toml`` of each code agent."""

    def __init__(  # noqa: PLR0913 - one argument for each part of the app
        self,
        db: Database,
        *,
        scheduler: Callable[[], Scheduler | None],
        outputs: Callable[[], Outputs | None],
        tool_names: Callable[[Agent], frozenset[str] | None],
        time_zone: Callable[[], tzinfo] = lambda: UTC,
        inputs: Callable[[], Inputs | None] = lambda: None,
        definition_check: Callable[[], DefinitionCheck | None] = lambda: None,
        events: ChangeEvents | None = None,
    ) -> None:
        self._db = db
        self._scheduler = scheduler
        self._outputs = outputs
        self._tool_names = tool_names
        self._time_zone = time_zone
        self._inputs = inputs
        self._definition_check = definition_check
        self._events = events

    async def last_valid(self, agent_id: str) -> Declarations | None:
        """The last valid version of an agent, or ``None``."""
        return await self._db.run(lambda c: get_last_valid(c, agent_id))

    # ------------------------------------------------------------ prepare

    async def prepare(self, agent: Agent, run_tree: RunTree) -> Plan:
        """Read and check ``agent.toml`` of a new run tree."""
        last = await self.last_valid(agent.id)
        entry = DEFAULT_ENTRY if last is None else last.entry
        form: InvocationForm = "dict" if last is None else last.invocation
        shadowed = shadowed_library(run_tree)
        data = _read(run_tree)
        parsed = data if isinstance(data, Invalid) else parse(data)
        if isinstance(parsed, Invalid):
            return Plan(entry, form, invalid=parsed, shadowed=shadowed)
        parsed = self._with_runtime(agent, parsed, last)
        checked = await self._check_core(agent, parsed)
        if checked is None:
            # The form check passed. With no last valid version, the entry
            # function of the file is the best guess.
            if last is None:
                entry, form = parsed.entry, parsed.invocation
            return Plan(entry, form, waiting=True, shadowed=shadowed)
        if checked:
            return Plan(
                entry, form, invalid=Invalid(parsed.sha256, checked), shadowed=shadowed
            )
        return Plan(
            parsed.entry, parsed.invocation, declarations=parsed, shadowed=shadowed
        )

    async def failed_plan(self, agent: Agent, run_tree: RunTree) -> Plan:
        """The plan after an unexpected error of ``prepare``: the last valid
        version, and a generic message (no detail of the error)."""
        try:
            last = await self.last_valid(agent.id)
        except Exception:
            _LOG.debug("code agent %s: no last valid version", agent.id)
            last = None
        text = "the app cannot check the file (internal error); see the app log"
        return Plan(
            DEFAULT_ENTRY if last is None else last.entry,
            "dict" if last is None else last.invocation,
            invalid=Invalid(None, (Message(FILE_NAME, text),)),
            shadowed=(),
        )

    def _with_runtime(
        self, agent: Agent, decl: Declarations, last: Declarations | None
    ) -> Declarations:
        """``decl`` with the checked runtime settings (TASK-82.2).

        The fixed ceilings, the harness features and the definition checks
        of the app (the allowed and known models, the cache lifetime table)
        check each field of ``[runtime]``. A field that is not valid keeps
        its last valid value, or has no value (the definition value
        applies). Its message goes into ``runtime_errors``."""
        values = dict(decl.runtime)
        found = list(decl.runtime_errors)
        found += _runtime_limits(agent.definition, values)
        check = self._definition_check()
        if check is not None and any(p.startswith("models.") for p in values):
            effective = AgentRuntime(values).apply(agent.definition)
            for err in check(effective):
                path = ".".join(str(p) for p in err.get("loc") or ())
                field = _field_of(path)
                if field is not None and field in values:
                    del values[field]
                    found.append(_msg(f"{RUNTIME_KEY}.{path}", str(err.get("msg"))))
        kept = {} if last is None else last.runtime
        for message in found:
            for field in _fields_of(message.loc):
                if field not in values and field in kept:
                    values[field] = kept[field]
        ordered = {p: values[p] for p in RUNTIME_FIELDS if p in values}
        return replace(
            decl, runtime=ordered, runtime_errors=tuple(found[:MAX_MESSAGES])
        )

    async def _check_core(  # noqa: PLR0912, PLR0915 - one check for each core limit
        self, agent: Agent, decl: Declarations
    ) -> tuple[Message, ...] | None:
        """A message for each core limit that the file breaks. An empty
        tuple: the file stays inside the core. ``None``: the check cannot
        run yet.

        The scheduling limits are the ones of the file under check
        (TASK-82.2): the agent sets them in ``[runtime]``."""
        scheduler = self._scheduler()
        outputs = self._outputs()
        env = None if scheduler is None else scheduler.tool_env()
        if scheduler is None or outputs is None or env is None:
            return None
        agent = _with_runtime(agent, decl)
        definition = agent.effective
        ctx = ToolContext(agent)
        found: list[Message] = []
        total = len(decl.triggers)
        limit = definition.scheduling.max_schedules
        if total > limit:
            found.append(
                _msg(
                    "triggers",
                    f"{total} triggers; the core permits at most {limit} "
                    "(scheduling.max_schedules)",
                )
            )
        now = datetime.now(UTC)
        for item_id, spec in decl.triggers.items():
            try:
                if spec.get("type") == "event":
                    SPEC_CHECKS["trigger"](ctx, env, dict(spec))
                elif not _passed(spec, now):
                    scheduler.check_schedule(agent, spec)
            except ScopeDeniedError as err:
                if err.code in _NOT_READY:
                    return None
                found.append(_msg(f"triggers.{item_id}", f"{err.code}: {err.message}"))
            except StoreError as err:
                found.append(_msg(f"triggers.{item_id}", f"{err.code}: {err.message}"))
        guardrails = definition.guardrails
        if len(decl.outputs) > guardrails.max_outputs:
            found.append(
                _msg(
                    "outputs",
                    f"{len(decl.outputs)} outputs; the core permits at most "
                    f"{guardrails.max_outputs} (guardrails.max_outputs)",
                )
            )
        found += _check_devices(ctx, env, decl)
        found += _check_inputs(decl, guardrails)
        last = await self.last_valid(agent.id)
        for key, spec in decl.inputs.items():
            before = None if last is None else last.inputs.get(key)
            if before is not None and before.get("platform") != spec["platform"]:
                found.append(
                    _msg(
                        f"inputs.{key}.platform",
                        "fixed_field: the platform of an input cannot change; "
                        "use a new key",
                    )
                )
        current = await outputs.specs(agent.id)
        for key, spec in decl.outputs.items():
            try:
                SPEC_CHECKS["output"](ctx, env, dict(spec))
            except ScopeDeniedError as err:
                found.append(_msg(f"outputs.{key}", f"{err.code}: {err.message}"))
                continue
            refused = guardrails.allows_output(key, str(spec["platform"]))
            if refused is not None:
                found.append(_msg(f"outputs.{key}", f"not_allowed: {refused}"))
            row = current.get(key)
            if row is not None and row.spec.get("platform") != spec["platform"]:
                found.append(
                    _msg(
                        f"outputs.{key}.platform",
                        "fixed_field: the platform of an output cannot change; "
                        "use a new key",
                    )
                )
        names = self._tool_names(agent)
        if names is None:
            return None
        unknown = [n for n in decl.llm_hidden if n not in names]
        if unknown:
            found.append(
                _msg(
                    "tools.llm_hidden",
                    "not a tool of the core: " + ", ".join(unknown),
                )
            )
        return tuple(found[:MAX_MESSAGES])

    # ------------------------------------------------------------ record

    async def record(self, agent: Agent, plan: Plan, run_tree: RunTree) -> None:
        """Record the events of a plan that do not wait for the worker: an
        invalid file (once for each file hash) and a shadowed library."""
        if plan.invalid is not None:
            await self._record_invalid(agent, plan.invalid, run_tree)
        if plan.shadowed:
            await self._record_shadowed(agent, plan.shadowed)

    async def _record_invalid(
        self, agent: Agent, invalid: Invalid, run_tree: RunTree
    ) -> None:
        errors = _capped(invalid.messages)
        last = await self.last_valid(agent.id)
        detail = {
            "fingerprint": FINGERPRINT,
            "sha256": invalid.sha256,
            "errors": errors,
            "kept_sha256": None if last is None else last.sha256,
            "commit": run_tree.commit,
            "dirty": run_tree.dirty,
        }

        def insert(conn: sqlite3.Connection) -> bool:
            previous = _last_event(conn, agent.id, (APPLIED, INVALID))
            if previous is not None and previous[0] == INVALID:
                old = previous[1]
                if old.get("sha256") == invalid.sha256 and old.get("errors") == errors:
                    return False
            records.insert_event(conn, agent.id, INVALID, FILE_NAME, detail)
            return True

        if await self._db.run(insert):
            _LOG.warning(
                "code agent %s: agent.toml is not valid; the last valid version "
                "stays: %s",
                agent.id,
                "; ".join(f"{m.loc}: {m.msg}" for m in invalid.messages[:3])[:500],
            )

    async def record_runtime(self, agent: Agent, plan: Plan, run_tree: RunTree) -> bool:
        """Record the runtime fields of a plan that are not valid
        (TASK-82.2), once for each file hash and set of messages. Return
        True when the event is new: the caller then starts one error
        turn."""
        decl = plan.declarations
        if decl is None:
            return False
        if not decl.runtime_errors:
            await self._record_runtime_valid(agent, decl, run_tree)
            return False
        errors = _capped(decl.runtime_errors)
        detail = {
            "sha256": decl.sha256,
            "errors": errors,
            "commit": run_tree.commit,
            "dirty": run_tree.dirty,
        }

        def insert(conn: sqlite3.Connection) -> bool:
            previous = _last_event(conn, agent.id, (RUNTIME_INVALID, RUNTIME_VALID))
            if previous is not None and previous[0] == RUNTIME_INVALID:
                old = previous[1]
                if old.get("sha256") == decl.sha256 and old.get("errors") == errors:
                    return False
            records.insert_event(conn, agent.id, RUNTIME_INVALID, FILE_NAME, detail)
            return True

        new: bool = await self._db.run(insert)
        if new:
            _LOG.warning(
                "code agent %s: a [runtime] field of agent.toml is not valid; "
                "it keeps its last valid value: %s",
                agent.id,
                "; ".join(f"{m.loc}: {m.msg}" for m in decl.runtime_errors[:3])[:500],
            )
        return new

    async def _record_runtime_valid(
        self, agent: Agent, decl: Declarations, run_tree: RunTree
    ) -> None:
        """Record that the ``[runtime]`` fields are valid again, once after
        each ``agent_toml_runtime_invalid``. A file that breaks again later
        then starts a new error turn, also when it has the hash of an
        earlier bad file."""
        detail = {
            "sha256": decl.sha256,
            "commit": run_tree.commit,
            "dirty": run_tree.dirty,
        }

        def insert(conn: sqlite3.Connection) -> None:
            previous = _last_event(conn, agent.id, (RUNTIME_INVALID, RUNTIME_VALID))
            if previous is not None and previous[0] == RUNTIME_INVALID:
                records.insert_event(conn, agent.id, RUNTIME_VALID, FILE_NAME, detail)

        await self._db.run(insert)

    async def _record_shadowed(self, agent: Agent, paths: tuple[str, ...]) -> None:
        detail = {
            "paths": list(paths),
            "message": "the tree overrides the client library hagent: "
            "import hagent loads the file of the tree",
        }

        def insert(conn: sqlite3.Connection) -> bool:
            previous = _last_event(conn, agent.id, (SHADOWED,))
            if previous is not None and previous[1].get("paths") == list(paths):
                return False
            records.insert_event(conn, agent.id, SHADOWED, paths[0], detail)
            return True

        if await self._db.run(insert):
            _LOG.warning(
                "code agent %s: %s shadows the client library", agent.id, paths[0]
            )

    # ------------------------------------------------------------ apply

    async def apply(
        self, agent: Agent, decl: Declarations, run_tree: RunTree
    ) -> list[str]:
        """Apply a checked version. Return the change lines.

        It deletes first, then changes, then creates, so a swap at a limit
        never passes the limit in between. A reload with no change writes
        nothing.
        """
        scheduler = self._scheduler()
        outputs = self._outputs()
        if scheduler is None or outputs is None:
            return []
        lines = ChangeLines()
        try:
            await self._apply_items(agent, decl, scheduler, outputs, lines)
        except (StoreError, ScopeDeniedError) as err:
            detail = {
                "sha256": decl.sha256,
                "changes": list(lines),
                "items": lines.items,
                "error": f"{err.code}: {err.message}"[:500],
                "commit": run_tree.commit,
            }
            await self._db.run(
                lambda c: records.insert_event(
                    c, agent.id, APPLY_FAILED, FILE_NAME, detail
                )
            )
            _LOG.warning(
                "code agent %s: a change of agent.toml failed: %s",
                agent.id,
                detail["error"],
            )
            return lines
        applied: dict[str, Any] = {
            "sha256": decl.sha256,
            "changes": list(lines),
            "items": lines.items,
            "commit": run_tree.commit,
            "dirty": run_tree.dirty,
        }

        if decl.notes:
            # A note goes with the event of a new file hash only.
            applied["changes"] = [*lines, *(f"- {n}" for n in decl.notes)]
            # The notes as texts for the chat (TASK-162): they have no item.
            applied["notes"] = list(decl.notes)

        def store(conn: sqlite3.Connection) -> bool:
            last = get_last_valid(conn, agent.id)
            if (
                last is not None
                and last.sha256 == decl.sha256
                and not lines
                and _same_outputs_rule(last, decl)
                and dict(last.runtime) == dict(decl.runtime)
            ):
                return False
            _put_last_valid(conn, agent.id, decl)
            records.insert_event(conn, agent.id, APPLIED, FILE_NAME, applied)
            return True

        if await self._db.run(store) and lines:
            _LOG.info(
                "code agent %s: agent.toml applied: %d changes", agent.id, len(lines)
            )
            if self._events is not None and any(
                item["kind"] == SETTING for item in lines.items
            ):
                # The readers that keep an agent (the scheduler) read it
                # again. The action is not a definition change: no
                # repository sync, no build and no reload follows.
                self._events.publish("agents", RUNTIME_ACTION, agent.id)
        inputs = self._inputs()
        if inputs is not None and any(x.startswith("- input ") for x in lines):
            await inputs.synced(agent.id)
        return lines

    async def _apply_items(
        self,
        agent: Agent,
        decl: Declarations,
        scheduler: Scheduler,
        outputs: Outputs,
        lines: ChangeLines,
    ) -> None:
        # The scheduling limits of the file apply (TASK-82.2): the sync
        # stores the new runtime only after the items.
        agent = _with_runtime(agent, decl)
        diff = _Diff.of(decl, await scheduler.agent_items(agent.id))
        rows = await outputs.specs(agent.id)
        # 0. Devices (TASK-137): the stray devices that outputs still name
        # go after the outputs moved away (step 4).
        stray = await _sync_devices(agent, decl, outputs, rows, lines)
        # 1. Deletes.
        for item in diff.stray:
            await scheduler.delete_item(agent.id, item.kind, item.id)
            lines.add("trigger", "removed", item.declared_id or item.id)
        for out_key, row in rows.items():
            if out_key not in decl.outputs:
                await outputs.delete(agent.id, "output", row.id)
                lines.add("output", "removed", out_key)
        # 2. Changes.
        await self._changes(agent, diff, decl, scheduler, lines)
        for out_key, spec in decl.outputs.items():
            found = rows.get(out_key)
            if found is not None and dict(spec) != found.spec:
                await outputs.update(agent.id, "output", found.id, spec)
                lines.add("output", "changed", out_key, spec)
        # 3. Creates.
        for item_id, spec in diff.wanted.items():
            if item_id not in diff.current:
                await scheduler.create_item(
                    agent.id, TRIGGER, spec, declared_id=item_id, limits=agent
                )
                lines.add(TRIGGER, "added", item_id, spec)
                if item_id in decl.disabled_triggers:
                    await _set_enabled(agent, scheduler, item_id, False, lines)
        for out_key, spec in decl.outputs.items():
            if out_key not in rows:
                await outputs.create(agent.id, "output", spec)
                lines.add("output", "added", out_key, spec)
        # 4. The stray devices that outputs named before the sync.
        for dev_key, device in stray.items():
            await outputs.delete(agent.id, "device", device.id)
            lines.add("device", "removed", dev_key)
        last = await self.last_valid(agent.id)
        _input_lines({} if last is None else last.inputs, decl.inputs, lines)
        _runtime_lines({} if last is None else last.runtime, decl.runtime, lines)

    @staticmethod
    async def _changes(
        agent: Agent,
        diff: _Diff,
        decl: Declarations,
        scheduler: Scheduler,
        lines: ChangeLines,
    ) -> None:
        for item_id, item in diff.current.items():
            spec = diff.wanted[item_id]
            if dict(spec) != item.spec:
                await scheduler.update_item(
                    agent.id, TRIGGER, item.id, spec, limits=agent
                )
                lines.add(TRIGGER, "changed", item_id, spec)
            enabled = item_id not in decl.disabled_triggers
            if item.enabled != enabled:
                await scheduler.set_item_enabled(agent.id, TRIGGER, item.id, enabled)
                state = "on" if enabled else "off"
                lines.add(TRIGGER, f"turned {state}", item_id)


def _with_runtime(agent: Agent, decl: Declarations) -> Agent:
    """``agent`` with the runtime of the file under check or sync
    (TASK-82.2)."""
    if has(agent.definition, Feature.DECLARATIONS):
        return replace(agent, runtime=AgentRuntime(decl.runtime))
    return agent


async def _set_enabled(
    agent: Agent,
    scheduler: Scheduler,
    item_id: str,
    enabled: bool,
    lines: ChangeLines,
) -> None:
    """Turn a new trigger off (``enabled = false``)."""
    for item in await scheduler.agent_items(agent.id):
        if item.declared_id == item_id:
            await scheduler.set_item_enabled(agent.id, TRIGGER, item.id, enabled)
            lines.add(TRIGGER, "turned off", item_id)
            return


def _check_devices(ctx: ToolContext, env: ToolEnv, decl: Declarations) -> list[Message]:
    """The check of the self tools for each declared device (TASK-137)."""
    found: list[Message] = []
    for key, spec in decl.devices.items():
        try:
            SPEC_CHECKS["device"](ctx, env, dict(spec))
        except ScopeDeniedError as err:
            found.append(_msg(f"devices.{key}", f"{err.code}: {err.message}"))
    return found


async def _sync_devices(
    agent: Agent,
    decl: Declarations,
    outputs: Outputs,
    rows: Mapping[str, OutputRow],
    lines: ChangeLines,
) -> dict[str, DeviceRow]:
    """Delete the stray devices that no output names now, then create and
    change the declared devices (TASK-137). Return the stray devices that
    outputs still name: the sync deletes them after the outputs."""
    devices = await outputs.device_specs(agent.id)
    stray = {k: d for k, d in devices.items() if k not in decl.devices}
    used = {r.spec.get("device") for r in rows.values()}
    for key in [k for k in stray if k not in used]:
        await outputs.delete(agent.id, "device", stray.pop(key).id)
        lines.add("device", "removed", key)
    for key, spec in decl.devices.items():
        device = devices.get(key)
        if device is None:
            await outputs.create(agent.id, "device", spec)
            lines.add("device", "added", key, spec)
        elif dict(spec) != device.spec:
            await outputs.update(agent.id, "device", device.id, spec)
            lines.add("device", "changed", key, spec)
    return stray


def _check_inputs(decl: Declarations, guardrails: Guardrails) -> list[Message]:
    """The core limits of the declared inputs (TASK-83): the outputs limit
    counts the outputs and the inputs together, each input passes the
    outputs allowlist, and the link form stays below the link bound."""
    from hagent_app.link.protocol import MAX_OUTPUTS_BYTES  # noqa: PLC0415 - cycle

    found: list[Message] = []
    if not decl.inputs:
        return found
    total = len(decl.outputs) + len(decl.inputs)
    if total > guardrails.max_outputs:
        found.append(
            _msg(
                "inputs",
                f"{len(decl.outputs)} outputs and {len(decl.inputs)} inputs; the "
                f"core permits at most {guardrails.max_outputs} together "
                "(guardrails.max_outputs)",
            )
        )
    for key, spec in decl.inputs.items():
        refused = guardrails.allows_output(key, str(spec["platform"]))
        if refused is not None:
            found.append(_msg(f"inputs.{key}", f"not_allowed: {refused}"))
    size = link_size(decl.inputs)
    if size > MAX_OUTPUTS_BYTES:
        found.append(
            _msg(
                "inputs",
                f"inputs_too_large: the inputs can have up to {size} bytes in "
                f"the HA link, more than {MAX_OUTPUTS_BYTES}; declare fewer "
                "inputs or shorten their options",
            )
        )
    return found


def _input_lines(
    old: Mapping[str, Mapping[str, Any]],
    new: Mapping[str, Mapping[str, Any]],
    lines: ChangeLines,
) -> None:
    """The changes of the declared inputs: removed, changed, added."""
    for key in old:
        if key not in new:
            lines.add("input", "removed", key)
    for key, spec in new.items():
        before = old.get(key)
        if before is not None and dict(before) != dict(spec):
            lines.add("input", "changed", key, spec)
    for key, spec in new.items():
        if key not in old:
            lines.add("input", "added", key, spec)


@dataclass(frozen=True, slots=True)
class _Diff:
    """The triggers of one agent against its declarations.

    ``wanted`` maps each declared ID to the spec. A one-off trigger whose
    time has passed is not wanted: it fired, or it can no longer fire.
    ``current`` holds the item of each declared ID that has one. ``stray``
    holds each other item: an item that the self tools made, or that the
    file no longer declares.
    agent.toml owns every item of a code agent.
    """

    wanted: dict[str, Mapping[str, Any]]
    current: dict[str, Item]
    stray: list[Item]

    @classmethod
    def of(cls, decl: Declarations, items: list[Item]) -> _Diff:
        now = datetime.now(UTC)
        wanted = {k: v for k, v in decl.triggers.items() if not _passed(v, now)}
        current: dict[str, Item] = {}
        stray: list[Item] = []
        for item in items:
            key = item.declared_id or ""
            if item.declared_id is None or key not in wanted or key in current:
                stray.append(item)
            else:
                current[key] = item
        return cls(wanted, current, stray)


def _field_of(path: str) -> str | None:
    """The runtime field of a location below ``[runtime]``, or ``None``."""
    for field in RUNTIME_FIELDS:
        if path == field or path.startswith(f"{field}."):
            return field
    return None


def _fields_of(loc: str) -> list[str]:
    """The runtime fields that a message location names: the field of a
    location in a field, or each field of a table that is not a table."""
    if loc == RUNTIME_KEY:
        return list(RUNTIME_FIELDS)
    path = loc.removeprefix(f"{RUNTIME_KEY}.")
    field = _field_of(path)
    if field is not None:
        return [field]
    return [f for f in RUNTIME_FIELDS if f.startswith(f"{path}.")]


def _runtime_limits(
    definition: AgentDefinition, values: dict[str, Any]
) -> list[Message]:
    """A message for each runtime field that breaks a fixed ceiling of the
    app (``agents/runtime.py``) or needs a feature that the harness does not
    have. Each such field leaves ``values``."""
    found: list[Message] = []

    def refuse(field: str, text: str) -> None:
        del values[field]
        found.append(_msg(f"{RUNTIME_KEY}.{field}", text))

    mode = values.get("concurrency.mode")
    if mode == "parallel" and not has(definition, Feature.PARALLEL):
        refuse(
            "concurrency.mode",
            "parallel needs a harness with parallel runs; this harness runs "
            "one invocation at a time",
        )
    interval = values.get("scheduling.min_interval_seconds")
    if interval is not None and interval < ceilings.MIN_INTERVAL_FLOOR_SECONDS:
        refuse(
            "scheduling.min_interval_seconds",
            f"the app permits at least {ceilings.MIN_INTERVAL_FLOOR_SECONDS} seconds",
        )
    count = values.get("scheduling.max_schedules")
    if count is not None and count > ceilings.MAX_SCHEDULES_CEILING:
        refuse(
            "scheduling.max_schedules",
            f"the app permits at most {ceilings.MAX_SCHEDULES_CEILING} triggers",
        )
    chars = values.get("tool_results.threshold_chars")
    if chars is not None and chars > ceilings.TOOL_RESULT_CHARS_CEILING:
        refuse(
            "tool_results.threshold_chars",
            f"the app permits at most {ceilings.TOOL_RESULT_CHARS_CEILING} characters",
        )
    return found


def _runtime_lines(
    old: Mapping[str, Any], new: Mapping[str, Any], lines: ChangeLines
) -> None:
    """The changes of the runtime settings (TASK-82.2): set, changed, or
    removed (the definition value applies again)."""
    for field in RUNTIME_FIELDS:
        before = old.get(field)
        after = new.get(field)
        name = f"{RUNTIME_KEY}.{field}"
        if field in old and field not in new:
            lines.add(SETTING, "removed", name)
        elif field in new and before != after:
            op = "changed" if field in old else "set"
            lines.add(SETTING, op, name, {"value": after})
