"""The ``python`` rule action (design section 10.8).

The rule stage and the backtest evaluator use this module. A rule script
runs in the code sandbox (design section 19.1):

1. ``script_input`` builds one JSON document: the invocation source, the
   input values, the caller data, the collected context and the time.
2. ``run_script`` checks that the agent may use the sandbox, and runs the
   script in a new empty scratch folder (``Sandbox.run_scratch``). The
   document goes to the standard input of the script.
3. ``parse_output`` reads the standard output as one JSON document. That
   document is the action output.

Every failure raises ``ScriptDeclined`` with a reason, and the rule
declines. The script never talks to HA: the sandbox has no network. So a
python rule stays a pure function of its input document, and a backtest
runs it with the recorded values.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from hagent_app.pipeline.rules.spec import (
    PYTHON_CPU_SECONDS,
    PYTHON_WALL_SECONDS,
    PythonAction,
)
from hagent_app.tools.base import ToolEnv, ToolUnavailableError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.sandbox.service import EffectiveLimits, Sandbox

# The largest input document in bytes.
MAX_INPUT_BYTES = 1024 * 1024
# The most characters of the error output in a decline reason.
MAX_REASON_STDERR = 300


class ScriptDeclined(Exception):  # noqa: N818 - a rule outcome
    """The script did not give an action output. The message says why."""


def sandbox_problem(
    definition: AgentDefinition, env: ToolEnv
) -> tuple[str, str] | None:
    """Why the agent cannot run a rule script now, as (code, message).

    ``None`` when the definition turns on ``tools.sandbox`` and the sandbox
    works on this system.
    """
    if not definition.tools.sandbox:
        return (
            "sandbox_off",
            "a python action needs the sandbox tool group (tools.sandbox), "
            "which the definition does not turn on",
        )
    if env.sandbox is None:
        return "sandbox_unavailable", "the sandbox is not available yet"
    try:
        service = env.sandbox.service()
        service.require_available()
    except ToolUnavailableError as err:
        return "sandbox_unavailable", str(err)
    return None


def rule_limits(base: EffectiveLimits, action: PythonAction) -> EffectiveLimits:
    """The limits of one script run.

    ``base`` holds the sandbox limits of the agent. The rule defaults and
    the values of the spec can only lower them.
    """
    own = action.limits
    wall = (
        PYTHON_WALL_SECONDS
        if own is None or own.wall_seconds is None
        else (own.wall_seconds)
    )
    cpu = (
        PYTHON_CPU_SECONDS
        if own is None or own.cpu_seconds is None
        else (own.cpu_seconds)
    )
    memory = base.memory_mb
    output = base.output_kb
    if own is not None and own.memory_mb is not None:
        memory = min(memory, own.memory_mb)
    if own is not None and own.output_kb is not None:
        output = min(output, own.output_kb)
    # The task limit no longer follows memory times processes (TASK-187):
    # the launcher bounds the private memory of the run instead.
    return replace(
        base,
        wall_seconds=min(base.wall_seconds, wall),
        cpu_seconds=min(base.cpu_seconds, cpu),
        memory_mb=memory,
        output_kb=output,
    )


def _json_default(value: Any) -> Any:
    """The JSON form of the few non-JSON types that rule values hold.

    A time becomes ISO 8601 text and a decimal a number. Any other type
    raises ``TypeError``, so no object turns into its ``str`` text.
    """
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        number = float(value)
        if not math.isfinite(number):
            msg = f"{value} is not a finite number"
            raise ValueError(msg)
        return number
    msg = f"a value of type {type(value).__name__} has no JSON form"
    raise TypeError(msg)


def script_input(
    *,
    source: str,
    inputs: Mapping[str, Any],
    data: Mapping[str, Any],
    context: Mapping[str, Any],
    now: datetime,
) -> bytes:
    """The input document of the script, as UTF-8 JSON.

    Raise ``ScriptDeclined`` when a value has no JSON form or the document
    is larger than ``MAX_INPUT_BYTES``.
    """
    document = {
        "source": source,
        "inputs": dict(inputs),
        "data": dict(data),
        "context": dict(context),
        "now": now.isoformat(),
    }
    try:
        text = json.dumps(
            document, allow_nan=False, ensure_ascii=False, default=_json_default
        )
    except (ValueError, TypeError, RecursionError) as err:
        msg = f"the input document has no JSON form: {err}"
        raise ScriptDeclined(msg) from err
    encoded = text.encode()
    if len(encoded) > MAX_INPUT_BYTES:
        msg = (
            f"the input document has {len(encoded)} bytes; the limit is "
            f"{MAX_INPUT_BYTES}"
        )
        raise ScriptDeclined(msg)
    return encoded


def _reject_constant(name: str) -> Any:
    msg = f"{name} is not valid JSON"
    raise ValueError(msg)


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        msg = f"{text} is not a finite number"
        raise ValueError(msg)
    return value


def _tail(text: str) -> str:
    text = text.strip()
    if len(text) > MAX_REASON_STDERR:
        text = "..." + text[-MAX_REASON_STDERR:]
    return text


def parse_output(result: Mapping[str, Any]) -> Any:
    """The action output from the result of the run.

    Raise ``ScriptDeclined`` when a limit stopped the run, the output passed
    the output limit, the exit code is not 0, or the standard output is not
    one JSON document.
    """
    limit = result.get("limit")
    stderr = _tail(str(result.get("stderr") or ""))
    if limit is not None:
        msg = f"the script stopped at the {limit} limit"
        if limit == "wall_time":
            msg = "the script timed out (wall_time limit)"
        raise ScriptDeclined(msg + (f": {stderr}" if stderr else ""))
    if result.get("stdout_truncated"):
        msg = "the script output passed the output limit"
        raise ScriptDeclined(msg)
    code = result.get("exit_code")
    if code != 0:
        msg = f"the script exited with code {code}"
        hint = result.get("limit_hint")
        if hint is not None:
            msg += f" (maybe the {hint} limit)"
        raise ScriptDeclined(msg + (f": {stderr}" if stderr else ""))
    stdout = str(result.get("stdout") or "")
    try:
        output = json.loads(
            stdout, parse_constant=_reject_constant, parse_float=_finite_float
        )
    except (ValueError, RecursionError) as err:
        msg = f"the script output is not one JSON document: {err}"
        raise ScriptDeclined(msg) from err
    return output


def rule_uid_key(agent_id: str) -> str:
    """The ``sandbox_uids`` key of the outer UID of the rule runs of an
    agent (TASK-187)."""
    return f"{agent_id}/rule"


async def run_script(
    agent_id: str,
    definition: AgentDefinition,
    env: ToolEnv,
    action: PythonAction,
    document: bytes,
) -> Any:
    """Run the script with ``document`` on stdin. Return the action output.

    Raise ``ScriptDeclined`` for each failure, also when the definition
    does not turn on ``tools.sandbox`` or the sandbox does not work.
    """
    # Imported here: the sandbox service imports the workspace and the
    # tools, and the rule templates must not load them.
    from hagent_app.sandbox.launcher import SandboxStartError  # noqa: PLC0415
    from hagent_app.sandbox.seccomp import SeccompUnavailableError  # noqa: PLC0415

    problem = sandbox_problem(definition, env)
    if problem is not None:
        msg = f"{problem[0]}: {problem[1]}"
        raise ScriptDeclined(msg)
    assert env.sandbox is not None  # noqa: S101 - sandbox_problem checks it
    service: Sandbox = env.sandbox.service()
    limits = rule_limits(env.sandbox.limits_for(definition), action)
    try:
        result = await service.run_scratch(
            agent_id,
            limits,
            "python",
            action.script,
            stdin=document,
            # Not the UID of the agent: a rule run must not share the process
            # limit of a long workspace run, and must not wait for it
            # (design section 10.8, TASK-187).
            uid_key=rule_uid_key(agent_id),
        )
    except StoreError as err:
        msg = f"{err.code}: {err.message}"
        raise ScriptDeclined(msg) from err
    except (ToolUnavailableError, SandboxStartError, SeccompUnavailableError) as err:
        msg = f"sandbox_unavailable: {err}"
        raise ScriptDeclined(msg) from err
    except OSError as err:
        msg = f"the sandbox failed: {type(err).__name__}: {err}"
        raise ScriptDeclined(msg) from err
    return parse_output(result)
