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
6. ``run`` on the prepared request. Just before it, the executor asks if
   the permission still holds (``tools/basis.py``). If not, it runs step 3
   again and refuses a call that would change. The audit row then says
   ``denied``. A tool that reads HA in pages does the same before each page.
7. For a call with an audit row: write the final status, also when the
   invocation is cancelled.

The executor writes every denied call to the audit log. It never raises
for a denial or a tool error: it returns a ``ToolResult`` for the model.

**Calls from a machine** (design-machine 5.2). A call from the channel of a
machine has ``ToolContext.origin`` ``machine``. It takes the same steps. In
step 5, each call gets an audit row, also a read. The row of a permitted
read (no HA change, no write, no audited tool) gets ``code_read``: the
retention rule deletes only such rows (TASK-66.16,
``agents/record_retention.py``).

The app has no approvals (TASK-159): the scope of the definition decides
each call, and no call waits for a person.
"""

from __future__ import annotations

import asyncio
import json
import logging
import weakref
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import replace
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ValidationError

from hagent_app import json_text
from hagent_app.agents.definition import AgentDefinition
from hagent_app.ha.client import HAError, HATooLargeError
from hagent_app.tools.audit import AuditCall, AuditLog
from hagent_app.tools.automation_tools import AUTOMATION_TOOLS, AUTOMATION_WRITES
from hagent_app.tools.base import (
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolResult,
    ToolSpec,
    ToolUnavailableError,
    call_changes_ha,
    call_writes,
)
from hagent_app.tools.basis import Basis, CheckedHA
from hagent_app.tools.config_file_tools import CONFIG_FILE_TOOLS, FILE_WRITES
from hagent_app.tools.ha_tools import HA_TOOLS, data_service
from hagent_app.tools.notes import NOTE_TOOLS
from hagent_app.tools.output_tools import OUTPUT_TOOLS
from hagent_app.tools.peer_tools import PEER_TOOLS
from hagent_app.tools.pin_tools import PIN_TOOLS
from hagent_app.tools.radio_tools import RADIO_TOOLS
from hagent_app.tools.registry import RegistryUnavailableError
from hagent_app.tools.scope import ScopeDeniedError, check_service_size
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.ha.client import HAClient

_LOG = logging.getLogger(__name__)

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


def tools_with(harness_tools: Iterable[Tool] = ()) -> tuple[Tool, ...]:
    """The tools of the surface with the tools of the harnesses
    (TASK-208.5). The harness tools go after the HA tools, so the model tool
    list keeps its order."""
    return HA_TOOLS + tuple(harness_tools) + _AFTER_HARNESS


_AFTER_HARNESS: tuple[Tool, ...] = (
    PEER_TOOLS
    + OUTPUT_TOOLS
    + PIN_TOOLS
    + RADIO_TOOLS
    + NOTE_TOOLS
    + AUTOMATION_TOOLS
    + CONFIG_FILE_TOOLS
)
# The tools of the surface: each executor has them. The harness tools come
# from the app (``ToolsComponent.harness_tools``).
SURFACE_TOOLS: tuple[Tool, ...] = tools_with()
# The origins whose calls each get an audit row, also a read: the channel of
# a machine (design-machine section 5.2). The permitted reads go by the
# retention rule (``code_read``).
AUDIT_EACH_CALL_ORIGINS = frozenset({"machine"})
# The refusal of arguments with NaN, Infinity or -Infinity (task-67).
NON_FINITE_MESSAGE = (
    "the arguments hold a number that is not finite (NaN or Infinity); "
    "JSON has no such numbers"
)
# The tools whose permitted calls change HA. The "Changes to HA" view of
# the audit log shows only these permitted calls (design section 7).
# No harness tool changes HA (``tests/test_tool_executor.py`` checks it). The
# writes of automations and config files are no tools, but they have audit rows
# (TASK-290, TASK-300).
HA_CHANGE_TOOLS: frozenset[str] = (
    frozenset(t.name for t in SURFACE_TOOLS if t.changes_ha)
    | AUTOMATION_WRITES
    | FILE_WRITES
)


# The checks of one call before the executor gives up.
MAX_CHECKS = 5


def _identity(prepared: Prepared) -> tuple[Any, ...]:
    """What a new check must give again: what goes to HA, and on which path.
    The entities of the data scan and the previous states can differ."""
    return prepared.request, prepared.read_only, prepared.audit_level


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
        self._ha_changes: dict[str, deque[float]] = {}

    def _check_ha_limit(self, ctx: ToolContext, *, reserve: bool) -> None:
        """Check or reserve one change in the agent's rolling 60 s window.

        The executor serves all transports on the same event loop. No await
        separates the final scope check, the reservation and the call.
        """
        limit = ctx.agent.definition.guardrails.max_ha_changes
        if limit is None:
            return
        now = monotonic()
        calls = self._ha_changes.setdefault(ctx.agent.id, deque())
        while calls and calls[0] <= now - 60:
            calls.popleft()
        if len(calls) >= limit:
            msg = f"guardrails.max_ha_changes permits {limit} HA changes in 60 s"
            raise ScopeDeniedError("rate_limited", msg)
        if reserve:
            calls.append(now)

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
            request=_audit_request(tool, arguments),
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
            request=_audit_request(tool, arguments),
            origin=ctx.origin,
        )
        if tool is None:
            return await self._deny(call, "unknown_tool", f"no tool named {name!r}")
        if not tool.available(ctx.definition):
            return await self._deny(
                call, "tool_off", f"the definition does not turn on {name}"
            )
        if name == "ha.call_service":
            try:
                check_service_size(arguments.get("data"), arguments.get("target"))
            except ScopeDeniedError as err:
                # Do not serialize the oversized request for the audit log.
                names = {
                    key: value[:100]
                    for key in ("domain", "service")
                    if isinstance(value := arguments.get(key), str)
                }
                return await self._deny(
                    replace(call, request=names), err.code, err.message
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

        # The scope check. The permission holds only for its basis.
        basis = self._env.grounds.take(ctx.agent, registry=tool.checks_registry)
        try:
            prepared = await self._check(ctx, tool, args)
        except ScopeDeniedError as err:
            return await self._deny(call, err.code, err.message)
        from_machine = ctx.origin in AUDIT_EACH_CALL_ORIGINS
        call = AuditCall(
            call.agent_id,
            call.agent_version,
            call.invocation_id,
            call.tool,
            prepared.audit_level or call.level,
            dict(prepared.request),
            ctx.origin,
            # TASK-66.16: only a permitted read from a machine can go by the
            # retention rule. An HA change, a write and an audited tool stay.
            code_read=from_machine
            and not call_changes_ha(tool, prepared)
            and not call_writes(tool, prepared)
            and not tool.audited,
        )

        # A dry run stops here for a call that writes.
        if ctx.dry_run and call_writes(tool, prepared):
            return await self._dry_run(call, tool, prepared)

        audit_id = None
        if call_changes_ha(tool, prepared) or tool.audited or from_machine:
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
            try:
                ctx, prepared, basis = await self._again(
                    ctx, tool, args, prepared, basis
                )
                # Include service calls from the automation tool. Managed
                # outputs use their own value limit.
                if (
                    (tool.group == "ha" or prepared.services)
                    and call_changes_ha(tool, prepared)
                    and not data_service(self._env, prepared)
                ):
                    self._check_ha_limit(ctx, reserve=True)
            except ScopeDeniedError as err:
                return await self._refuse(call, audit_id, err)
            check = partial(self._again, ctx, tool, args, prepared, basis)
            env = replace(self._env, check=check)
            if tool.paged:
                env = replace(env, ha=cast("HAClient", CheckedHA(env.ha, check)))
            # Nothing waits between this point and the start of ``run``.
            data = await tool.run(ctx, env, prepared)
            if tool.checks_answer:
                await self._again(ctx, tool, args, prepared, basis)
        except ScopeDeniedError as err:
            # The permission ended between two pages, and HA got the first ones. Or it
            # ended while the tool waited for its change, and HA got none.
            await self._finish(audit_id, "error", err.message)
            return ToolResult(False, error_code=err.code, error=err.message)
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

    async def _check(self, ctx: ToolContext, tool: Tool, args: Any) -> Prepared:
        """``authorize``. Each failure is a ``ScopeDeniedError``."""
        try:
            if tool.name == "ha.admin_change" and not ctx.dry_run:
                # Avoid even the previous-version lookup at a full window.
                # Reserve only after authorization and revalidation.
                self._check_ha_limit(ctx, reserve=False)
            return await tool.authorize(ctx, self._env, args)
        except ScopeDeniedError:
            raise
        except RegistryUnavailableError as err:
            code, message = "registry_unavailable", str(err)
        except ToolUnavailableError as err:
            code, message = "unavailable", str(err)
        except StoreError as err:
            # A validation error or a missing target of a change tool.
            code, message = err.code, err.message
        except HATooLargeError as err:
            code, message = "too_large", str(err)
        except (HAError, TimeoutError) as err:
            code, message = "ha_error", f"the check failed: {err}"
        except Exception:
            # Fail closed, and record the attempt.
            _LOG.exception("the check of tool %s failed", tool.name)
            code = "check_failed"
            message = "the check failed because of an internal error"
        raise ScopeDeniedError(code, message)

    async def _again(
        self,
        ctx: ToolContext,
        tool: Tool,
        args: Any,
        prepared: Prepared,
        basis: Basis,
    ) -> tuple[ToolContext, Prepared, Basis]:
        """The permission as it is now (``tools/basis.py``). When its basis
        changed, check the original arguments again. Raise
        ``ScopeDeniedError`` when the check fails or gives another request.

        It returns with no wait after the last look at the basis."""
        grounds = self._env.grounds
        for _ in range(MAX_CHECKS):
            if grounds.holds(basis):
                return ctx, prepared, basis
            agent = await grounds.definitions.current(ctx.agent)
            if agent is None or not tool.available(agent.definition):
                msg = "the definition does not turn on the tool any more"
                raise ScopeDeniedError("tool_off", msg)
            ctx = replace(ctx, agent=agent)
            basis = grounds.take(agent, registry=tool.checks_registry)
            found = await self._check(ctx, tool, args)
            if _identity(found) != _identity(prepared):
                msg = (
                    "the access of the agent or the HA registries changed during "
                    "the call, and the request would change; try again"
                )
                raise ScopeDeniedError("request_changed", msg)
            prepared = found
        msg = "the access of the agent changed again and again; try again"
        raise ScopeDeniedError("request_changed", msg)

    async def _refuse(
        self, call: AuditCall, audit_id: int | None, err: ScopeDeniedError
    ) -> ToolResult:
        """Deny a call that did not run and that can have its audit row."""
        if audit_id is None:
            return await self._deny(call, err.code, err.message)
        try:
            await self._audit.refused(audit_id, call, err.code, err.message)
        except Exception:
            _LOG.exception("cannot record the refusal in audit row %s", audit_id)
        return ToolResult(
            False, error_code=err.code, error=err.message, audit_id=audit_id
        )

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
