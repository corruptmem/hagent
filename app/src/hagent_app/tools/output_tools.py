"""The ``output.set`` tool: set the values of managed outputs (task-64).

A **managed output** is an HA entity that the agent defines with the
``self`` tools (kind ``output``). The tool belongs to the ``self`` group.

Scope rule: the agent ID comes from the invocation, never from the
arguments. The arguments name keys only, and ``authorize`` looks them up
among the outputs of the invocation agent. A key of another agent is
therefore an unknown key: no call can reach the output of another agent.
Each value passes the check of its spec in ``authorize``, before ``run``.
A dry run (a test invocation, a backtest or a shadow run) stops after
``authorize``, so it never stores a value or reaches the link.

Shadow mode (TASK-150): the outputs of an agent are its own entities, not
external entities. A code agent in shadow mode sets them for real, as in
live mode: the value reaches HA. Only the default call of a command of the
conversation (``ToolContext.record_own``, a dry run) records each checked
value as a would-be write, one for each key.

Each write gets a new HA context ID. The integration uses it for the state
write, and the own-write tracker of the scheduler knows it, so that a
subscription of the agent sees the change as its own write (design
section 12).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import Field, StringConstraints

from hagent_app.outputs.spec import Key, OutputValueError, check_value
from hagent_app.outputs.store import new_context_id
from hagent_app.tools.base import (
    Args,
    Prepared,
    ShadowAction,
    ShadowEntry,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import OutputAccess

MAX_VALUES = 50
Value = bool | int | float | Annotated[str, StringConstraints(max_length=1000)] | None


class OutputSetArgs(Args):
    """Arguments of ``output.set``: a value for each key."""

    values: Annotated[dict[Key, Value], Field(min_length=1, max_length=MAX_VALUES)]


def _outputs(env: ToolEnv) -> OutputAccess:
    if env.outputs is None:
        msg = "managed outputs are not available yet"
        raise ToolUnavailableError(msg)
    return env.outputs


async def check_values(
    ctx: ToolContext, env: ToolEnv, values: dict[str, Any]
) -> dict[str, Any]:
    """Check each value against the spec of the agent's own output."""
    specs = await _outputs(env).output_specs(ctx.agent.id)
    checked: dict[str, Any] = {}
    for key, value in values.items():
        spec = specs.get(key)
        if spec is None:
            raise ScopeDeniedError(
                "unknown_output",
                f"you have no output {key!r}; create it with self.create "
                "(kind output) first",
            )
        try:
            checked[key] = check_value(spec, value)
        except OutputValueError as err:
            raise ScopeDeniedError("invalid_value", str(err)) from err
    return checked


def output_entries(values: dict[str, Any]) -> list[ShadowEntry]:
    """One would-be write for each checked output value."""
    return [
        ShadowEntry(
            kind="output", target=key, arguments={"key": key, "value": v}, value=v
        )
        for key, v in values.items()
    ]


class OutputSet(Tool):
    """Set the values of one or more of the agent's managed outputs."""

    name = "output.set"
    group = "self"
    description = (
        "Set the values of your managed outputs: values maps each output key "
        "to its value. A binary_sensor takes true or false, an enum sensor "
        "one of its options, a sensor with a unit, state_class or numeric "
        "device_class a number, and another sensor a text of at most 255 "
        "characters. null sets the state unknown. Send an unchanged value to "
        "confirm it; a confirmation does not count against the limit of 120 "
        "changed values in 60 s. Create outputs with self.create (kind output)."
    )
    code_description = (
        description.removesuffix(
            "Create outputs with self.create (kind output)."
        ).rstrip()
        + " Declare outputs in [outputs] of agent.toml. Each output is"
        " required: write or confirm it within its staleness duration"
        " (stale_after_seconds of the output or of [freshness], default 300),"
        " or the next turn gets a stale-outputs error. To keep a value, send"
        " it again unchanged. required = false makes an output optional."
    )
    args_model = OutputSetArgs
    changes_ha = True
    writes = True
    # Approval rules can name the prefix: output and output.*.
    approval_refs = ("output",)

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: OutputSetArgs
    ) -> Prepared:
        checked = await check_values(ctx, env, dict(args.values))
        return Prepared({"values": checked}, checked)

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # The outputs are the agent's own entities (TASK-150): a shadow call
        # sets them as a live call does. The default call of a command of
        # the conversation changes no data, so it records.
        return "record" if ctx.record_own else "run"

    def shadow_entries(self, prepared: Prepared) -> list[ShadowEntry]:
        values: dict[str, Any] = prepared.payload
        return output_entries(values)

    async def recorded_result(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> Any:
        """The result of a live write (TASK-146), for a recorded call
        (``record_own``). A key whose value equals its newest would-be value
        is a confirmation, as in live mode. The executor makes the result
        before it records the write."""
        values: dict[str, Any] = prepared.payload
        now = datetime.now(UTC)
        before: Mapping[str, Any] = {}
        if env.shadow_overlay is not None:
            before = await env.shadow_overlay.last_outputs(ctx.agent.id, values, now)
        changed = [k for k, v in values.items() if k not in before or before[k] != v]
        confirmed = [k for k in values if k not in changed]
        return {"changed": changed, "confirmed": confirmed, "at": now.isoformat()}

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        values: dict[str, Any] = prepared.payload
        observer = env.calls
        context_id = new_context_id()
        token = None if observer is None else observer.call_started(ctx.agent.id)
        stored = False
        try:
            result = await _outputs(env).set_values(
                ctx.agent.id,
                values,
                context_id=context_id,
                invocation_id=ctx.invocation_id,
            )
            stored = True
        finally:
            if observer is not None and token is not None:
                observer.call_finished(token, context_id if stored else None)
        return result


OUTPUT_TOOLS: tuple[Tool, ...] = (OutputSet(),)
