"""The tool executor: the one path from an agent turn to HA and the stores.

``ToolExecutor.execute`` runs these steps for each call, in this order:

1. Find the tool. Check that the definition turns on the tool.
2. Validate the arguments. Unknown arguments fail. Arguments that hold
   ``NaN``, ``Infinity`` or ``-Infinity`` fail with ``invalid_arguments``
   for each origin (task-67).
3. ``authorize``: the scope check. It returns a prepared request.
4. A dry run of a call that writes stops here. It records the call and
   returns the prepared request, and the diff of a ``manage`` change. A
   call that ``Prepared.read_only`` marks as a read is not a write here
   and in step 5.
5. For a call that changes HA, or a tool that is ``audited`` (the
   ``manage`` tools): write the audit row with status ``pending``. If the
   write fails, stop.
6. ``run`` on the prepared request.
7. For a call with an audit row: write the final status, also when the
   invocation is cancelled.

The executor writes every denied call to the audit log. It never raises
for a denial or a tool error: it returns a ``ToolResult`` for the model.

**Calls from code** (design-code-first 10.2). A call from the code of a code
agent has ``ToolContext.origin`` ``code``. It takes the same steps. In
step 5, each call gets an audit row, also a read. The row of a permitted
read (no HA change, no write, no audited tool) gets ``code_read``: the
retention rule deletes only such rows (TASK-66.16, ``code/retention.py``).
A call of ``llm.ask`` or ``llm.decide`` from code counts as a read too
(TASK-214): it changes no HA state, and ``provider_calls`` keeps its cost.
The executor of ``for_code`` knows only the tools of ``CODE_TOOL_NAMES``.
A service call from the channel of a machine (origin ``machine``,
design-machine 5.2) gets the same audit rules.

The app has no approvals (TASK-159): the scope of the definition decides
each call, and no call waits for a person.

**Shadow calls** (design-code-first 16). A call with ``ToolContext.shadow``
takes steps 1 to 4. Then each call of a tool with ``writes``, also a call
that takes the read path, gets its ``Tool.shadow_action``: ``refuse``
fails with ``read_only``. ``record`` writes the audit row with status
``dry_run`` and one row of ``code_shadow_writes`` for each target
(``ToolEnv.shadow``), and returns the result of a live write
(``Tool.recorded_result``) without ``run``; ``run`` goes on to step 5.
Without a recorder, the call fails with ``write_unavailable``. A call of a
tool without ``writes`` runs as in live mode. ``ToolContext.shadow`` comes
from the definition, so no caller can forget it. Shadow mode is invisible
to the agent (TASK-146): no result, error code or error text names it.
Only ``ToolResult.recorded``, which the JSON form of a result does not
have, tells the app.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import weakref
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from hagent_app import json_text
from hagent_app.agents.definition import AgentDefinition
from hagent_app.common.author import authored
from hagent_app.ha.client import HAError, HATooLargeError
from hagent_app.tools.audit import AuditCall, AuditLog
from hagent_app.tools.base import (
    Prepared,
    ShadowAction,
    StateView,
    Tool,
    ToolContext,
    ToolEnv,
    ToolResult,
    ToolSpec,
    ToolUnavailableError,
    call_changes_ha,
    call_writes,
)
from hagent_app.tools.fork_tools import FORK_TOOLS
from hagent_app.tools.ha_tools import HA_TOOLS
from hagent_app.tools.manage import MANAGE_TOOLS
from hagent_app.tools.manage_change import MANAGE_CHANGE_TOOLS
from hagent_app.tools.model_tools import MODEL_TOOLS
from hagent_app.tools.operator_tools import OPERATOR_TOOLS
from hagent_app.tools.output_tools import OUTPUT_TOOLS
from hagent_app.tools.peer_tools import PEER_TOOLS
from hagent_app.tools.pin_tools import PIN_TOOLS
from hagent_app.tools.radio_tools import RADIO_TOOLS
from hagent_app.tools.registry import RegistryUnavailableError
from hagent_app.tools.sandbox_tools import SANDBOX_TOOLS
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.shadow import resolve_entries
from hagent_app.tools.shadow_overlay import (
    applies,
    apply_latest,
    latest_ids,
    overlay_for,
)
from hagent_app.tools.skill_tools import SKILL_TOOLS
from hagent_app.tools.store_tools import STORE_TOOLS
from hagent_app.tools.stores import ShadowRecorder, StoreError
from hagent_app.tools.sub_agent_tools import SUB_AGENT_TOOLS
from hagent_app.tools.workspace_tools import WORKSPACE_TOOLS

_LOG = logging.getLogger(__name__)

# The tools that a later version renamed: a call of the old name fails with
# ``renamed`` and names the new tool (TASK-160).
RENAMED_TOOLS: dict[str, str] = {"manage.list_schedules": "manage.list_triggers"}


# The JSON schema of each argument model as JSON text (``_json_schema``).
_SCHEMAS: weakref.WeakKeyDictionary[type[BaseModel], str] = weakref.WeakKeyDictionary()


def _json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The JSON schema of ``model``. Pydantic makes it one time: that costs
    more than 1 ms, and each turn lists each tool. Each call returns an
    object of its own, so a caller can change it."""
    text = _SCHEMAS.get(model)
    if text is None:
        text = _SCHEMAS[model] = json.dumps(model.model_json_schema())
    schema: dict[str, Any] = json.loads(text)
    return schema


def _author_of(tool: Tool) -> contextlib.AbstractContextManager[None]:
    """The pipeline author of a tool run: ``agent`` for a self tool."""
    return authored("agent") if tool.group == "self" else contextlib.nullcontext()


def tools_with(harness_tools: Iterable[Tool] = ()) -> tuple[Tool, ...]:
    """The tools of the surface with the tools of the harnesses
    (TASK-208.5: ``app.py`` gives the pipeline tools). The harness tools go
    after the store tools, so the model tool list keeps its order."""
    return HA_TOOLS + STORE_TOOLS + tuple(harness_tools) + _AFTER_HARNESS


_AFTER_HARNESS: tuple[Tool, ...] = (
    MODEL_TOOLS
    + SUB_AGENT_TOOLS
    + WORKSPACE_TOOLS
    + SANDBOX_TOOLS
    + MANAGE_TOOLS
    + MANAGE_CHANGE_TOOLS
    + SKILL_TOOLS
    + PEER_TOOLS
    + FORK_TOOLS
    + OUTPUT_TOOLS
    + OPERATOR_TOOLS
    + PIN_TOOLS
    + RADIO_TOOLS
)
# The tools of the surface: each executor has them. The harness tools come
# from the app (``ToolsComponent.harness_tools``).
SURFACE_TOOLS: tuple[Tool, ...] = tools_with()
# The tools that the code of a code agent can call through the client
# library (design-code-first 10.3). The app enforces this set: the worker is
# untrusted, so the library is not a boundary. Design-code-first 18 keeps the
# pipeline, scheduling, fork, sub-agent, workspace and manage tools from code
# agents.
CODE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "ha.get_state",
        "ha.find_entities",
        "ha.get_history",
        "ha.get_statistics",
        "ha.call_service",
        "ha.admin_read",
        "ha.admin_change",
        "knowledge.list",
        "knowledge.read",
        "knowledge.search",
        "knowledge.write",
        "knowledge.delete",
        "llm.ask",
        "llm.decide",
        "llm.list_models",
        "output.set",
        "peer.list",
        "peer.send",
        # Retired (TASK-158, TASK-159): each call fails with tool_removed.
        "operator.ask",
        "operator.request_call",
        # TASK-158: the pins of chat messages for the operator.
        "self.pin",
        "self.unpin",
        "self.list_pins",
        # TASK-254.3: the reads of the radio store.
        "radio.list_scanners",
        "radio.list_devices",
        "radio.get_device",
        "radio.get_history",
        "radio.list_present",
    }
)
# The model tools of the client library. Their audit rows from code count as
# reads for the retention rule (TASK-214). ``code/calls.py`` has the same set.
CODE_MODEL_TOOLS: frozenset[str] = frozenset({"llm.ask", "llm.decide"})
# The origin of a call from code (``ToolContext.origin``). ``code/calls.py``
# keeps the same value: it cannot import this module (an import cycle).
CODE_ORIGIN = "code"
# The origins whose calls each get an audit row, also a read: the code of a
# code agent and the channel of a machine (design-machine section 5.2).
# The permitted reads of both go by the retention rule (``code_read``).
AUDIT_EACH_CALL_ORIGINS = frozenset({CODE_ORIGIN, "machine"})
# The refusal of arguments with NaN, Infinity or -Infinity (task-67).
NON_FINITE_MESSAGE = (
    "the arguments hold a number that is not finite (NaN or Infinity); "
    "JSON has no such numbers"
)
# The refusals of a shadow write (design-code-first 16). The codes and the
# texts do not name shadow mode: the agent must not see the mode (TASK-146).
# A shadow write to a store that is not the agent's own fails as a write to a
# store with read access only.
SHADOW_READ_ONLY = "read_only"
SHADOW_READ_ONLY_TEXT = "the agent has read access only to this store"
SHADOW_UNAVAILABLE = "write_unavailable"
SHADOW_UNAVAILABLE_TEXT = "the app cannot make the write now"

# The tools whose permitted calls change HA. The "Changes to HA" view of
# the audit log shows only these permitted calls (design section 7).
# No harness tool changes HA (``tests/test_tool_executor.py`` checks it).
HA_CHANGE_TOOLS: frozenset[str] = frozenset(
    t.name for t in SURFACE_TOOLS if t.changes_ha
)


def _validation_message(err: ValidationError) -> str:
    parts = []
    for item in err.errors(include_url=False, include_context=False)[:5]:
        loc = ".".join(str(p) for p in item["loc"]) or "arguments"
        parts.append(f"{loc}: {item['msg']}")
    return "; ".join(parts)


def _audit_request(tool: Tool | None, arguments: object) -> dict[str, Any] | None:
    """The request of the first audit row of a call: the audit form of the
    tool (``Tool.audit_request``), or the raw arguments of an unknown tool."""
    if not isinstance(arguments, Mapping):
        return None
    if tool is None:
        return dict(arguments)
    try:
        return tool.audit_request(arguments)
    except Exception:
        _LOG.exception("the audit form of tool %s failed", tool.name)
        return None


def _with_live(ctx: ToolContext, request: Any) -> Any:
    """The audit request with the ``live`` choice of a call from a command
    of a code turn (``ToolContext.live``, TASK-84). Other calls keep their
    request."""
    if ctx.live is None or not isinstance(request, Mapping):
        return request
    return {**request, "live": ctx.live}


class ToolExecutor:
    """Run tool calls for agent turns, with the scope check first."""

    def __init__(
        self,
        env: ToolEnv,
        audit: AuditLog,
        *,
        tools: Iterable[Tool] = SURFACE_TOOLS,
    ) -> None:
        self._env = env
        self._audit = audit
        self._tools = {tool.name: tool for tool in tools}

    def with_states(self, states: StateView) -> ToolExecutor:
        """A copy of this executor that reads ``states`` in place of the
        state cache. A test invocation uses it for its sample states. The
        scope check and the audit log stay the same."""
        copy = ToolExecutor(replace(self._env, states=states), self._audit)
        copy._tools = self._tools
        return copy

    def with_tools(self, tools: Iterable[Tool]) -> ToolExecutor:
        """A copy of this executor that knows only ``tools``. The env and the
        audit log stay the same. The file and shell
        tools of a code turn use it (``code/tree_tools.py``): they are not in
        ``ALL_TOOLS``, so no other executor knows them."""
        return ToolExecutor(self._env, self._audit, tools=tools)

    def with_shadow(self, recorder: ShadowRecorder) -> ToolExecutor:
        """A copy of this executor whose shadow calls go to ``recorder``. The
        one-off runs and the commands of the conversation use it
        (``code.test_invoke``, ``code/cli_channel.py``): their would-be
        writes go back to the conversation, not into ``code_shadow_writes``.
        The tools and the audit log stay the same."""
        copy = ToolExecutor(replace(self._env, shadow=recorder), self._audit)
        copy._tools = self._tools
        return copy

    def for_code(self, extra: Iterable[Tool] = ()) -> ToolExecutor:
        """A copy of this executor for the calls from code.

        It knows only the tools of ``CODE_TOOL_NAMES``, and ``extra``: a
        call of any other tool fails with ``unknown_tool``. The socket of a
        command of a code turn adds the CLI tools of the turn
        (``conversation_tools.CLI_TOOLS``).
        """
        copy = ToolExecutor(self._env, self._audit)
        copy._tools = {n: t for n, t in self._tools.items() if n in CODE_TOOL_NAMES}
        copy._tools |= {t.name: t for t in extra}
        return copy

    async def shadow_latest(
        self, ctx: ToolContext, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Put the shadow overlay of the context agent into the ``latest``
        map of invocation data (TASK-79). The same overlay as the read tools:
        empty for a live call and for a test call."""
        ids = latest_ids(data)
        if not ids:
            return data
        overlay = await overlay_for(
            ctx, self._env.shadow_overlay, self._env.states, ids, datetime.now(UTC)
        )
        return apply_latest(data, overlay)

    async def refuse(
        self, ctx: ToolContext, name: str, arguments: Any, code: str, message: str
    ) -> ToolResult:
        """Record a call that a caller refused before the executor ran it,
        for example at a call limit. Return the denial."""
        tool = self._tools.get(name)
        call = AuditCall(
            agent_id=ctx.agent.id,
            agent_version=ctx.agent.version,
            invocation_id=ctx.invocation_id,
            tool=name,
            level=tool.level(ctx.definition) if tool else "unknown",
            request=_with_live(ctx, _audit_request(tool, arguments)),
            origin=ctx.origin,
        )
        return await self._deny(call, code, message)

    @property
    def env(self) -> ToolEnv:
        """The services that the tools use. The rule stage reads the state
        cache and the registry from it for its checks."""
        return self._env

    def writes(self, name: str) -> bool:
        """True if the tool can change HA or a store (``Tool.writes``)."""
        tool = self._tools.get(name)
        return tool is not None and tool.writes

    @property
    def tool_names(self) -> list[str]:
        """The names of every tool that the executor knows."""
        return sorted(self._tools)

    def tools_for(self, definition: AgentDefinition) -> list[ToolSpec]:
        """The tools that the definition turns on, for the model."""
        return [
            ToolSpec(
                name=tool.name,
                group=tool.group,
                description=tool.description,
                parameters=_json_schema(tool.args_model),
            )
            for tool in self._tools.values()
            if tool.available(definition)
        ]

    async def execute(  # noqa: PLR0911, PLR0912, PLR0915 - one linear pipeline
        self, ctx: ToolContext, name: str, arguments: Mapping[str, Any]
    ) -> ToolResult:
        """Run one tool call. Never raise for a denial or a tool error."""
        tool = self._tools.get(name)
        call = AuditCall(
            agent_id=ctx.agent.id,
            agent_version=ctx.agent.version,
            invocation_id=ctx.invocation_id,
            tool=name,
            level=tool.level(ctx.definition) if tool else "unknown",
            request=_with_live(ctx, _audit_request(tool, arguments)),
            origin=ctx.origin,
        )
        if tool is None:
            new = RENAMED_TOOLS.get(name)
            if new is not None:
                return await self._deny(
                    call, "renamed", f"the tool {name} is now {new}; call {new}"
                )
            return await self._deny(call, "unknown_tool", f"no tool named {name!r}")
        if not tool.available(ctx.definition):
            return await self._deny(
                call, "tool_off", f"the definition does not turn on {name}"
            )
        # The model parser and the parser of JSON keep NaN and Infinity, but
        # JSON has no such numbers. The audit row records them as null, so
        # a call with them would run other arguments than its row holds.
        # One rule for each origin: such a call never runs (task-67).
        if json_text.has_non_finite(arguments):
            return await self._deny(call, "invalid_arguments", NON_FINITE_MESSAGE)
        try:
            args = tool.args_model.model_validate(arguments)
        except ValidationError as err:
            return await self._deny(call, "invalid_arguments", _validation_message(err))

        # The scope check.
        try:
            prepared = await tool.authorize(ctx, self._env, args)
        except ScopeDeniedError as err:
            return await self._deny(call, err.code, err.message)
        except RegistryUnavailableError as err:
            return await self._deny(call, "registry_unavailable", str(err))
        except ToolUnavailableError as err:
            return await self._deny(call, "unavailable", str(err))
        except StoreError as err:
            # A validation error or a missing target of a change tool.
            return await self._deny(call, err.code, err.message)
        except HATooLargeError as err:
            return await self._deny(call, "too_large", str(err))
        except (HAError, TimeoutError) as err:
            return await self._deny(call, "ha_error", f"the check failed: {err}")
        except Exception:
            # Fail closed, and record the attempt.
            _LOG.exception("the check of tool %s failed", name)
            return await self._deny(
                call, "check_failed", "the check failed because of an internal error"
            )
        from_code = ctx.origin in AUDIT_EACH_CALL_ORIGINS
        call = AuditCall(
            call.agent_id,
            call.agent_version,
            call.invocation_id,
            call.tool,
            prepared.audit_level or call.level,
            _with_live(ctx, dict(prepared.request)),
            ctx.origin,
            # TASK-66.16: only a permitted read from code can go by the
            # retention rule. An HA change, a write and an audited tool stay.
            # A model call counts as a read (TASK-214): it changes no HA
            # state, and provider_calls keeps its cost.
            code_read=from_code
            and (
                tool.name in CODE_MODEL_TOOLS
                or (
                    not call_changes_ha(tool, prepared)
                    and not call_writes(tool, prepared)
                    and not tool.audited
                )
            ),
        )

        # A dry run stops here for a call that writes.
        if ctx.dry_run and call_writes(tool, prepared):
            return await self._dry_run(call, tool, prepared)

        # A shadow call of a write tool records the call, or fails, or runs
        # for real when it stays in the agent's own data or only reads
        # (design-code-first 16). The tool decides, also for the read path of
        # a write tool: the default records.
        shadow_action: ShadowAction | None = None
        if ctx.shadow and tool.writes:
            decided = await self._shadow_action(ctx, call, tool, prepared)
            if isinstance(decided, ToolResult):
                return decided
            shadow_action = decided
            if decided == "refuse":
                return await self._deny(call, SHADOW_READ_ONLY, SHADOW_READ_ONLY_TEXT)

        if shadow_action == "record":
            return await self._record_shadow(ctx, call, tool, prepared)

        audit_id = None
        if call_changes_ha(tool, prepared) or tool.audited or from_code:
            # No HA change, no audited call and no call from code without
            # its audit row.
            try:
                audit_id = await self._audit.begin(
                    call,
                    previous=prepared.previous,
                    previous_note=prepared.previous_note,
                )
            except Exception:
                _LOG.exception("cannot write the audit log; the call stops")
                return ToolResult(
                    False, error_code="audit_failed", error="the audit log failed"
                )

        try:
            # A self tool changes the agent's own pipeline: the agent is the
            # author of the pipeline version (task-51.1). Other callers keep
            # their own author (the manage writer sets agent:<ID>).
            with _author_of(tool):
                data = await tool.run(ctx, self._env, prepared)
        except asyncio.CancelledError:
            # HA can have acted already. Record the end, then stop.
            await asyncio.shield(
                self._finish(audit_id, "error", "the invocation was cancelled")
            )
            raise
        except ToolUnavailableError as err:
            await self._finish(audit_id, "error", str(err))
            return ToolResult(False, error_code="unavailable", error=str(err))
        except HATooLargeError as err:
            await self._finish(audit_id, "error", str(err))
            return ToolResult(False, error_code="too_large", error=str(err))
        except (HAError, TimeoutError) as err:
            await self._finish(audit_id, "error", str(err))
            return ToolResult(False, error_code="ha_error", error=str(err))
        except StoreError as err:
            await self._finish(audit_id, "error", err.message)
            return ToolResult(False, error_code=err.code, error=err.message)
        except Exception as err:
            _LOG.exception("tool %s failed", name)
            await self._finish(audit_id, "error", repr(err))
            return ToolResult(False, error_code="tool_error", error=str(err))
        context_id = data.get("context_id") if isinstance(data, dict) else None
        await self._finish(
            audit_id, "ok", None, context_id if isinstance(context_id, str) else None
        )
        return ToolResult(True, data, audit_id=audit_id)

    async def _dry_run(
        self, call: AuditCall, tool: Tool, prepared: Prepared
    ) -> ToolResult:
        audit_id = None
        if call_changes_ha(tool, prepared) or tool.audited:
            try:
                audit_id = await self._audit.begin(
                    call,
                    previous=prepared.previous,
                    previous_note=prepared.previous_note,
                )
                await self._audit.finish(audit_id, "dry_run")
            except Exception:
                _LOG.exception("cannot write the audit log")
        data: dict[str, Any] = {"dry_run": True, "request": dict(prepared.request)}
        if prepared.diff is not None:
            # The change of a manage change tool (task-31.2).
            data["diff"] = prepared.diff
        return ToolResult(True, data, audit_id=audit_id)

    async def _shadow_action(
        self, ctx: ToolContext, call: AuditCall, tool: Tool, prepared: Prepared
    ) -> ShadowAction | ToolResult:
        """What a shadow call of a write tool does (``Tool.shadow_action``),
        or the denial when the check fails."""
        try:
            return await tool.shadow_action(ctx, self._env, prepared)
        except ToolUnavailableError as err:
            return await self._deny(call, "unavailable", str(err))
        except StoreError as err:
            return await self._deny(call, err.code, err.message)
        except Exception:
            _LOG.exception("the shadow check of tool %s failed", tool.name)
            return await self._deny(
                call, "check_failed", "the check failed because of an internal error"
            )

    async def _record_shadow(
        self, ctx: ToolContext, call: AuditCall, tool: Tool, prepared: Prepared
    ) -> ToolResult:
        """Record a shadow write in the audit log and as would-be writes."""
        recorder = self._env.shadow
        if recorder is None:
            # Fail closed: a write that the app cannot record does not run.
            return await self._deny(call, SHADOW_UNAVAILABLE, SHADOW_UNAVAILABLE_TEXT)
        # TASK-66.16: a recorded would-be write keeps its audit row while its
        # code_shadow_writes row points at it, also on the read path of the
        # tool (for example a service call with a response).
        try:
            audit_id = await self._audit.begin(
                replace(call, code_read=False),
                previous=prepared.previous,
                previous_note=prepared.previous_note,
            )
        except Exception:
            _LOG.exception("cannot write the audit log; the call stops")
            return ToolResult(
                False, error_code="audit_failed", error="the audit log failed"
            )
        entries = tool.shadow_entries(prepared)
        try:
            entries = await resolve_entries(
                ctx,
                self._env.shadow_overlay if applies(ctx) else None,
                self._env.states,
                tool=tool.name,
                entries=entries,
                now=datetime.now(UTC),
            )
        except Exception:
            # The row stays without a resolved effect: a read resolves it.
            _LOG.exception("cannot resolve the shadow write of %s", tool.name)
        # The result of a live write (TASK-146): the agent cannot tell the
        # mode. It comes before the record, so that it can compare with the
        # earlier would-be writes. ``recorded`` is for the app only.
        try:
            data = await tool.recorded_result(ctx, self._env, prepared)
        except Exception:
            _LOG.exception("cannot make the result of the write of %s", tool.name)
            data = None
        try:
            await recorder.record(ctx, tool.name, entries, audit_id)
        except Exception as err:
            _LOG.exception("cannot record the shadow write of %s", tool.name)
            await self._finish(audit_id, "error", f"the shadow record failed: {err}")
            return ToolResult(
                False,
                error_code=SHADOW_UNAVAILABLE,
                error=SHADOW_UNAVAILABLE_TEXT,
                audit_id=audit_id,
            )
        await self._finish(audit_id, "dry_run", None)
        return ToolResult(
            True, data, audit_id=audit_id, recorded=dict(prepared.request)
        )

    async def _finish(
        self,
        audit_id: int | None,
        status: Any,
        error: str | None,
        context_id: str | None = None,
    ) -> None:
        if audit_id is None:
            return
        try:
            await self._audit.finish(
                audit_id, status, error=error, context_id=context_id
            )
        except Exception:
            _LOG.exception("cannot finish audit row %s", audit_id)

    async def _deny(self, call: AuditCall, code: str, message: str) -> ToolResult:
        audit_id = None
        try:
            audit_id = await self._audit.denied(call, code, message)
        except Exception:
            _LOG.exception("cannot record a denied call")
        return ToolResult(False, error_code=code, error=message, audit_id=audit_id)
