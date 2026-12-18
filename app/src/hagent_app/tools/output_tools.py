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

Output attributes (TASK-152): ``attributes`` maps an output key of
``values`` to an object. Each attribute value is a JSON value (TASK-253).
HA shows the object as the state attributes of the entity. The attributes
are part of the value: a key without attributes clears them, and the same
value with other attributes is a change, not a confirmation.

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

from hagent_app.outputs.spec import (
    ATTRIBUTE_NAME_PATTERN,
    Key,
    OutputValueError,
    check_attributes,
    check_value,
    same_write,
)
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
AttributeName = Annotated[str, StringConstraints(pattern=ATTRIBUTE_NAME_PATTERN)]
# Any: ``check_attributes`` checks each JSON value. A recursive JSON schema
# can fail at a provider.
Attributes = dict[AttributeName, Any]


class OutputSetArgs(Args):
    """Arguments of ``output.set``: a value for each key, and optional
    attributes for each value (TASK-152)."""

    values: Annotated[dict[Key, Value], Field(min_length=1, max_length=MAX_VALUES)]
    attributes: (
        Annotated[dict[Key, Attributes], Field(max_length=MAX_VALUES)] | None
    ) = None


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


def check_attributes_of(
    values: Mapping[str, Any], attributes: Mapping[str, Any] | None
) -> dict[str, dict[str, Any]]:
    """Check the attributes of each value (TASK-152). The result names only
    keys with attributes."""
    found = dict(attributes or {})
    stray = sorted(set(found) - set(values))
    if stray:
        raise ScopeDeniedError(
            "invalid_value",
            f"attributes for {', '.join(stray)} need a value in values",
        )
    checked: dict[str, dict[str, Any]] = {}
    for key, attrs in found.items():
        try:
            parsed = check_attributes(key, attrs)
        except OutputValueError as err:
            raise ScopeDeniedError("invalid_value", str(err)) from err
        if parsed:
            checked[key] = parsed
    return checked


def output_entries(
    values: dict[str, Any], attributes: Mapping[str, Any] | None = None
) -> list[ShadowEntry]:
    """One would-be write for each checked output value."""
    entries: list[ShadowEntry] = []
    for key, v in values.items():
        arguments: dict[str, Any] = {"key": key, "value": v}
        attrs = (attributes or {}).get(key)
        if attrs:
            arguments["attributes"] = dict(attrs)
        entries.append(
            ShadowEntry(kind="output", target=key, arguments=arguments, value=v)
        )
    return entries


class OutputSet(Tool):
    """Set the values of one or more of the agent's managed outputs."""

    name = "output.set"
    group = "self"
    description = (
        "Set the values of your managed outputs: values maps each output key "
        "to its value. A binary_sensor takes true or false, an enum sensor "
        "one of its options, a sensor with a unit, state_class or numeric "
        "device_class a number, and another sensor a text of at most 255 "
        "characters. null sets the state unknown. Optional attributes maps "
        "an output key of values to an object of state attributes (names "
        "a-z, 0-9 and _; each value any JSON value, lists and objects too; "
        "at most 14336 bytes as JSON); HA shows them on the entity. They "
        "are part of the value: a write without them clears them. Send the same value "
        "and attributes again to confirm it; a "
        "confirmation does not count against the limit of changed values "
        "in 60 s (guardrails.max_output_changes, default 120). Create "
        "outputs with self.create (kind output)."
    )
    code_description = (
        description.removesuffix(
            "Create outputs with self.create (kind output)."
        ).rstrip()
        + " Declare outputs in [outputs] of agent.toml. Each output is"
        " required: write or confirm it within its staleness duration"
        " (stale_after_seconds of the output or of [freshness], default 300),"
        " or the next turn gets a stale-outputs error. To keep a value, send"
        " it again unchanged, with the same attributes. required = false makes"
        " an output optional. The outputs of a result set no attributes, so"
        " they clear the attributes of a key."
    )
    args_model = OutputSetArgs
    changes_ha = True
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: OutputSetArgs
    ) -> Prepared:
        checked = await check_values(ctx, env, dict(args.values))
        attributes = check_attributes_of(checked, args.attributes)
        request: dict[str, Any] = {"values": checked}
        if attributes:
            request["attributes"] = attributes
        return Prepared(request, {"values": checked, "attributes": attributes})

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # The outputs are the agent's own entities (TASK-150): a shadow call
        # sets them as a live call does. The default call of a command of
        # the conversation changes no data, so it records.
        return "record" if ctx.record_own else "run"

    def shadow_entries(self, prepared: Prepared) -> list[ShadowEntry]:
        payload: dict[str, Any] = prepared.payload
        return output_entries(payload["values"], payload["attributes"])

    async def recorded_result(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> Any:
        """The result of a live write (TASK-146), for a recorded call
        (``record_own``). A key whose value equals its newest would-be value
        is a confirmation, as in live mode. The executor makes the result
        before it records the write."""
        values: dict[str, Any] = prepared.payload["values"]
        attributes: dict[str, Any] = prepared.payload["attributes"]
        now = datetime.now(UTC)
        before: Mapping[str, tuple[Any, Mapping[str, Any]]] = {}
        if env.shadow_overlay is not None:
            before = await env.shadow_overlay.last_outputs(ctx.agent.id, values, now)
        changed = [
            k
            for k, v in values.items()
            if k not in before or not same_write(v, attributes.get(k, {}), *before[k])
        ]
        confirmed = [k for k in values if k not in changed]
        return {"changed": changed, "confirmed": confirmed, "at": now.isoformat()}

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        values: dict[str, Any] = prepared.payload["values"]
        attributes: dict[str, Any] = prepared.payload["attributes"]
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
                attributes=attributes,
            )
            stored = True
        finally:
            if observer is not None and token is not None:
                observer.call_finished(token, context_id if stored else None)
        return result


OUTPUT_TOOLS: tuple[Tool, ...] = (OutputSet(),)
