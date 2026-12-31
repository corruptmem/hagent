"""Messages of the integration link, version 1, revision 28. See ``docs/link.md``.

Each message is one JSON object in one WebSocket text frame. ``type`` names
the message. A command from the integration has an integer ``id``. The app
answers each command with one ``response`` message with the same ``id``.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hagent_app.agents import Agent
from hagent_app.common.attachments import Attachment
from hagent_app.common.inboxes import checked_inbox
from hagent_app.common.people import clean_name
from hagent_app.entities.fields import shown
from hagent_app.harness.descriptor import Feature, has
from hagent_app.router.models import InvocationRequest, InvocationResult

# An integration closes the link when ``protocol`` is not the number that it
# knows. A change that an old integration can ignore therefore raises the
# revision only (task-64: revision 2 adds the managed outputs; TASK-66.8.1:
# revision 3 adds the blocked fingerprints of a code agent; TASK-83:
# revision 4 adds the inputs of an agent and the command ``input``; TASK-131:
# revision 5 adds the spent budgets of an agent; TASK-137: revision 6 adds
# the managed devices and the output field ``device``; TASK-138: revision 7
# adds the approval delivery problems; TASK-150: revision 8 sends the
# outputs and devices of a code agent in shadow mode as in live mode. It
# adds no field, so an integration of each revision reads it; TASK-152:
# revision 9 adds the output field ``attributes``; TASK-153: revision 10
# adds the run durations ``last_invocation`` and ``last_turn``; TASK-158:
# revision 11 adds the open pins ``pins`` of a code agent. TASK-159 removed
# the approvals: the app sends an empty approval delivery list in each
# ``hello``, so that an integration clears its delivery repair issue; the
# revision stays); TASK-186: revision 12 adds the credit balance ``credit``
# in the ``hello`` and the message ``credit``; TASK-219: revision 13 adds
# the database size ``database`` in the ``hello`` and the message
# ``database``; TASK-208.6 and TASK-66.21: revision 14 adds the spent
# installation budgets ``installation_budgets`` in the ``hello`` and the
# message of the same name, and the git size warning ``repo_size`` of a code
# agent; TASK-253: revision 17 lets an output attribute be any JSON value,
# lists and objects too. It adds no field; TASK-254.1: revision 18 adds the
# radio tap: the ``radio`` field of the ``hello``, the message ``radio`` and
# the command ``radio_records``; TASK-266.2: revision 19 adds the field
# ``inbox`` of the command ``invoke``; TASK-271: revision 20 adds the input
# field ``device`` and the field ``user_name`` of the command ``input``. The
# managed inputs of machine agents use the messages of revision 4. TASK-279:
# revision 23 adds the field ``unit`` of the command ``input`` for a number
# and for the temperatures of a climate. TASK-292.36: revision 24 adds the
# snapshot field ``cost_day_start``. TASK-293.12: revision 25 adds the spend
# comparison ``spend`` in the ``hello`` and the message ``spend``. TASK-293.4:
# revision 26 adds the field ``result_key`` of the command ``invoke``. TASK-300:
# revision 27 adds the config files of HA: the messages ``config_files``,
# ``config_files_result`` and ``config_files_state``. TASK-303: revision 28 adds
# the true ``last_reported`` of the states: the messages ``last_reported`` and
# ``last_reported_result``.
PROTOCOL_VERSION = 1
PROTOCOL_REVISION = 28
# TASK-272: revision 21 adds more kinds of outputs and inputs. The integration
# sends its own revision in this header of the upgrade request. No header means
# an older integration: the app then leaves out what it cannot handle
# (``for_revision``).
REVISION_HEADER = "X-Hagent-Integration-Revision"
KINDS_REVISION = 21
# TASK-275: revision 22 adds the input ``light``.
LIGHT_REVISION = 22
# The message that fires one event of an event output, and the answer to it. The
# answer is no command: it has the ID of the event and gets no response.
OUTPUT_EVENT = "output_event"
OUTPUT_EVENT_RESULT = "output_event_result"
# The longest wait for the answer. The integration fires at most 3 s after it got the
# message, so an answer that is not here then does not come.
EVENT_SECONDS = 5.0
# TASK-300: a question of the app about the config files of HA, and its answer. The
# integration sends the state after the hello and after a change of its option.
# Neither message of the integration is a command, so it gets no response.
CONFIG_FILES = "config_files"
CONFIG_FILES_RESULT = "config_files_result"
CONFIG_FILES_STATE = "config_files_state"
# TASK-303: a question of the app about the true ``last_reported`` of the states, and
# a part of the answer. The last part has ``done``.
LAST_REPORTED = "last_reported"
LAST_REPORTED_RESULT = "last_reported_result"
LAST_REPORTED_REVISION = 28
# The longest wait for the whole answer.
LAST_REPORTED_SECONDS = 30.0
# The command of the integration for the bytes of an image output.
OUTPUT_IMAGE = "output_image"
_EVENT_ERRORS = frozenset(
    {"unknown_output", "entity_disabled", "not_ready", "invalid_event"}
)
_REVISION = re.compile(r"[0-9]{1,6}")
_OLD_OUTPUTS = frozenset({"sensor", "binary_sensor"})
_OLD_INPUTS = frozenset({"button", "select", "number", "text", "switch"})
# The new sensor device classes whose value is a date or a time.
_TIME_CLASSES = frozenset({"date", "timestamp"})
# The most bytes of the value of one ``input`` command as JSON.
MAX_INPUT_BYTES = 64 * 1024


def integration_revision(header: str | None) -> int:
    """The revision of the integration, or 0 for an older one with no header."""
    if header is None or not _REVISION.fullmatch(header):
        return 0
    return int(header)


def event_error(message: Mapping[str, Any]) -> tuple[str, str] | None:
    """The code and the text of a refused event, or ``None`` when HA took it. The app
    does not trust the integration: another code is ``not_ready``."""
    if message.get("ok") is True:
        return None
    error = message.get("error")
    found = error if isinstance(error, Mapping) else {}
    code, text = found.get("code"), found.get("message")
    known = code if isinstance(code, str) and code in _EVENT_ERRORS else "not_ready"
    return known, shown(text) if isinstance(text, str) else "HA did not take the event"


def needed_revision(kind: str, item: Mapping[str, Any]) -> int:
    """The first revision of an integration that can handle ``item``, one entry of
    the snapshot list ``kind`` (``outputs`` or ``inputs``). 0: each one."""
    if kind == "inputs" and item.get("platform") == "light":
        return LIGHT_REVISION
    return 0 if _known_before_kinds(kind, item) else KINDS_REVISION


def _known_before_kinds(kind: str, item: Mapping[str, Any]) -> bool:
    platform = item.get("platform")
    if kind == "inputs":
        return platform in _OLD_INPUTS
    if platform == "sensor" and item.get("device_class") == "uptime":
        # It existed before revision 21, but only a time makes it work. An old
        # integration keeps the entity as long as it has no value.
        return item.get("value") is None
    return (
        platform in _OLD_OUTPUTS
        and item.get("state_class") != "measurement_angle"
        and not (platform == "sensor" and item.get("device_class") in _TIME_CLASSES)
    )


def old_warning(
    kind: str, item: Mapping[str, Any], revision: int
) -> dict[str, str] | None:
    """The warning of a ``PUT`` for an output or an input that an integration of
    ``revision`` is too old for, or ``None`` when it shows it as asked."""
    needed = needed_revision(kind, item) or KINDS_REVISION
    if revision >= needed:
        return None
    if needed_revision(kind, item) or item.get("device_class") == "uptime":
        text = "HA does not show this entity"
    elif kind == "inputs" and item.get("mode") == "password":
        text = "HA shows the text of this password"
    else:
        return None
    return {
        "code": "integration_too_old",
        "message": f"{text}: the hagent integration in HA is older than link "
        f"revision {needed}; the operator must update it",
    }


def _old_agent(agent: Mapping[str, Any], revision: int) -> dict[str, Any]:
    kept = {
        kind: [i for i in agent[kind] if needed_revision(kind, i) <= revision]
        for kind in ("outputs", "inputs")
        if kind in agent
    }
    return {**agent, **kept}


def for_revision(message: dict[str, Any], revision: int) -> dict[str, Any]:
    """``message`` without the outputs and the inputs that an integration of
    ``revision`` cannot handle. The other entities of the agent stay."""
    # The newest revision that added a kind: revisions 23 to 28 add none.
    if revision >= LIGHT_REVISION:
        return message
    if message.get("type") == "agent":
        return {**message, "agent": _old_agent(message["agent"], revision)}
    if message.get("type") == "hello":
        return {
            **message,
            "agents": [_old_agent(a, revision) for a in message["agents"]],
        }
    return message


# The ``hello`` field and the message type of the radio tap settings, and the
# command of the radio records (revision 18, TASK-254.1). The objects are in
# ``hagent_app.radio``.
RADIO = "radio"
RADIO_RECORDS = "radio_records"
# The ``hello`` field and the message type of the database size (revision
# 13, TASK-219). The object is ``diagnostics.database.database_state``:
# ``large`` true raises one repair issue, false clears it, ``None`` (no read
# yet) changes no issue.
DATABASE = "database"
# The ``hello`` field and the message type of the spent budgets of the
# harnesses (revision 14, TASK-208.6). Since revision 15 no item has the
# scope ``no_agent`` (TASK-231.6).
INSTALLATION_BUDGETS = "installation_budgets"
# The ``hello`` field and the message type of the credit balance of the
# OpenRouter account (revision 12, TASK-186).
CREDIT = "credit"


def credit_state(status: dict[str, Any] | None) -> dict[str, Any]:
    """The ``credit`` object of the ``hello`` and the ``credit`` message.

    ``low`` is true while the balance is below the threshold. The
    integration then shows one repair issue. False removes the issue.
    ``None`` (a key, but no good read yet, for example just after an app
    start) changes no issue. ``balance_usd`` and ``threshold_usd`` are for
    the issue text. ``status`` is ``CreditWatcher.status()``, or ``None``
    without an OpenRouter key: never low.
    """
    if status is None:
        return {"low": False, "balance_usd": None, "threshold_usd": None}
    known = status.get("balance_usd") is not None
    return {
        "low": bool(status.get("low")) if known else None,
        "balance_usd": status.get("balance_usd"),
        "threshold_usd": status.get("threshold_usd"),
    }


# The ``hello`` field and the message type of the spend comparison (revision 25,
# TASK-293.12).
SPEND = "spend"
_SPEND_FIELDS = ("day", "provider_usd", "recorded_usd", "threshold_usd")


def spend_state(status: dict[str, Any] | None) -> dict[str, Any]:
    """The ``spend`` object of the ``hello`` and the ``spend`` message.

    ``differs`` is true while the spend that OpenRouter reports for a day is above the
    recorded spend by more than the setting. The integration then shows one repair
    issue. False removes the issue. ``None`` (a key, but no read since the app start)
    changes no issue. ``status`` is ``ProvidersComponent.spend_status()``, or ``None``
    without an OpenRouter key."""
    found = status or {"differs": False}
    return {name: found.get(name) for name in ("differs", *_SPEND_FIELDS)}


# The snapshot field of the open pins of an agent (revision 11).
PINS = "pins"
# The snapshot fields of the run durations (revision 10, TASK-153).
LAST_INVOCATION = "last_invocation"
# The ``hello`` field of the approval delivery problems (revision 7,
# TASK-138). The app always sends an empty list now (TASK-159).
APPROVAL_DELIVERY = "approval_delivery"
LINK_PATH = "/api/link/ws"
# Attachments travel as base64 inside an invoke command. The app accepts
# 8 MiB of attachments (``ATTACHMENT_MAX_BYTES``), which is 11 MiB as base64.
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
# The largest ``outputs`` list of one agent snapshot that the app sends
# (review M2, R2). A larger list stays out of the snapshot, and the field
# ``outputs_withheld`` is true. The ``hello`` holds each agent, so it can
# still pass MAX_MESSAGE_BYTES: the app then also leaves out ``outputs`` of
# the largest agents until the ``hello`` fits. A create or an update of an
# output that can pass this bound fails (``outputs_too_large``).
MAX_OUTPUTS_BYTES = 1024 * 1024
# The snapshot field that tells the integration that the app left out the
# outputs for their size (review R2). The integration then keeps the last
# list, but shows each output entity as unavailable.
OUTPUTS_WITHHELD = "outputs_withheld"
DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 3600.0
# The integration can invoke from these sources only.
LINK_SOURCES = frozenset({"invoke", "ai_task", "ai_task_evaluate", "assist"})
# The longest JSON text of a last result in an agent snapshot.
LAST_RESULT_MAX_CHARS = 16_000

# Agent status values (design section 6).
STATUS_IDLE = "idle"
STATUS_RUNNING = "running"
STATUS_BUDGET = "budget_spent"
STATUS_OFF = "off"
STATUS_ERROR = "error"
# Machine agents only (revision 16, TASK-210.9).
STATUS_STOPPED = "stopped"
STATUS_UNAVAILABLE = "unavailable"

# Error codes of the link itself. Router codes pass through unchanged.
INVALID_MESSAGE = "invalid_message"
UNKNOWN_COMMAND = "unknown_command"
TIMEOUT = "timeout"
NOT_FOUND = "not_found"


class LinkError(Exception):
    """A command failed. The app sends ``code`` and the message back."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class InvokeCommand:
    """A parsed ``invoke`` command."""

    request: InvocationRequest
    wait: bool
    timeout: float
    on_timeout: str | None


def response(msg_id: int, data: Any) -> dict[str, Any]:
    """A successful response."""
    return {"type": "response", "id": msg_id, "success": True, "data": data}


def error_response(msg_id: int | None, code: str, message: str) -> dict[str, Any]:
    """A failed response."""
    return {
        "type": "response",
        "id": msg_id,
        "success": False,
        "error": {"code": code, "message": message},
    }


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise LinkError(INVALID_MESSAGE, f"{name!r} must be an object")
    return dict(value)


def _attachments(value: Any) -> tuple[Attachment, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise LinkError(INVALID_MESSAGE, "'attachments' must be a list")
    items = []
    for raw in value:
        if not isinstance(raw, Mapping):
            raise LinkError(INVALID_MESSAGE, "each attachment must be an object")
        try:
            data = base64.b64decode(str(raw["data"]), validate=True)
            items.append(Attachment(str(raw["name"]), str(raw["mime_type"]), data))
        except (KeyError, binascii.Error) as err:
            msg = "an attachment needs name, mime_type and base64 data"
            raise LinkError(INVALID_MESSAGE, msg) from err
        except ValueError as err:
            raise LinkError(INVALID_MESSAGE, str(err)) from err
    return tuple(items)


# The conversation IDs of HA (chat log IDs, ULIDs) match this. The ID goes
# into the agent history, so it must not hold a line break (task-24).
CONVERSATION_ID = re.compile(r"[A-Za-z0-9_.:\-]{1,128}")


def parse_invoke(msg: Mapping[str, Any]) -> InvokeCommand:
    """Parse an ``invoke`` command. Raise ``LinkError`` if it is not valid."""
    agent_id = msg.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id:
        raise LinkError(INVALID_MESSAGE, "'agent_id' must be a text")
    source = msg.get("source", "invoke")
    if source not in LINK_SOURCES:
        raise LinkError(INVALID_MESSAGE, f"source {source!r} is not allowed")
    text = msg.get("text")
    if text is not None and not isinstance(text, str):
        raise LinkError(INVALID_MESSAGE, "'text' must be a text")
    conversation_id = msg.get("conversation_id")
    if conversation_id is not None and (
        not isinstance(conversation_id, str)
        or not CONVERSATION_ID.fullmatch(conversation_id)
    ):
        raise LinkError(
            INVALID_MESSAGE,
            "'conversation_id' must be 1 to 128 letters, digits, '_', '-', '.' or ':'",
        )
    schema = msg.get("result_schema")
    result_schema = None if schema is None else _mapping(schema, "result_schema")
    wait = msg.get("wait", True)
    if not isinstance(wait, bool):
        raise LinkError(INVALID_MESSAGE, "'wait' must be true or false")
    timeout = msg.get("timeout", DEFAULT_TIMEOUT)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int | float)
        or not 0 < timeout <= MAX_TIMEOUT
    ):
        raise LinkError(
            INVALID_MESSAGE, f"'timeout' must be a number from 0 to {MAX_TIMEOUT:g}"
        )
    on_timeout = msg.get("on_timeout")
    if on_timeout not in {None, "cancel", "continue"}:
        raise LinkError(INVALID_MESSAGE, "'on_timeout' must be cancel or continue")
    inbox = msg.get("inbox")
    if inbox is not None and source != "invoke":
        raise LinkError(INVALID_MESSAGE, "'inbox' needs the source 'invoke'")
    result_key = msg.get("result_key")
    if result_key is not None and (
        not isinstance(result_key, str) or source == "assist"
    ):
        raise LinkError(
            INVALID_MESSAGE, "'result_key' must be a text, and not for 'assist'"
        )
    try:
        request = InvocationRequest(
            agent_id,
            source,
            inbox=checked_inbox(inbox),
            text=text,
            data=_mapping(msg.get("data"), "data"),
            conversation_id=conversation_id,
            result_schema=result_schema,
            caller=_mapping(msg.get("caller"), "caller"),
            attachments=_attachments(msg.get("attachments")),
            result_key=result_key,
        )
    except ValueError as err:
        raise LinkError(INVALID_MESSAGE, str(err)) from err
    return InvokeCommand(request, wait, float(timeout), on_timeout)


def clip_result(value: Any) -> tuple[Any, bool]:
    """Return the value, or ``None`` and true if its JSON text is too long."""
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) > LAST_RESULT_MAX_CHARS:
        return None, True
    return value, False


def last_result_data(result: InvocationResult, finished_at: str) -> dict[str, Any]:
    """The ``last_result`` object of an agent snapshot."""
    value, clipped = clip_result(result.result)
    data: dict[str, Any] = {
        "invocation_id": result.invocation_id,
        "status": result.status,
        "path": result.path,
        "result": value,
        "finished_at": finished_at,
    }
    if clipped:
        data["result_clipped"] = True
    if result.error_code is not None:
        data["error"] = {"code": result.error_code, "message": result.error}
    return data


def agent_snapshot(  # noqa: PLR0913
    agent: Agent,
    *,
    status: str,
    running: int,
    cost_today_usd: float | None,
    last_result: Mapping[str, Any] | None,
    outputs: list[dict[str, Any]] | None = None,
    inputs: list[dict[str, Any]] | None = None,
    budgets: list[dict[str, Any]] | None = None,
    devices: list[dict[str, Any]] | None = None,
    durations: Mapping[str, Mapping[str, Any] | None] | None = None,
    pins: Mapping[str, Any] | None = None,
    cost_day_start: datetime | None = None,
) -> dict[str, Any]:
    """The ``agent`` object of the ``hello`` and ``agent`` messages.

    ``budgets`` lists the spent daily budgets that stop the calls of the
    agent (revision 5, TASK-131): its own, those of the parent agents that
    pay for its calls, and the installation budget. An
    empty list clears their repair issues in HA. ``None`` leaves the field
    out when the app cannot read the budgets: the integration then changes
    no budget issue.

    ``outputs`` is the complete list of the managed outputs of the agent,
    with their values (revision 2, task-64). ``None`` leaves the field out:
    the integration then changes no output entity. The app sends ``None``
    when it cannot read the outputs, so that a read failure never deletes
    the output entities (review M1).

    ``devices`` is the complete list of the managed devices of the agent
    (revision 6, TASK-137). The app sends it together with ``outputs`` only:
    ``None`` leaves it out, and the integration then changes no device.

    ``inputs`` is the complete list of the managed inputs of the agent, with
    their values (revision 4, TASK-83; since TASK-271 for machine agents).
    ``None`` leaves the field out when the app cannot read the inputs: the
    integration then changes no input entity.

    ``durations`` maps ``last_invocation`` to its duration object or
    ``None`` (revision 10, TASK-153, ``link/durations.py``). A key that is
    not in the map stays out of the snapshot: the app could not read it.

    ``pins`` holds the open pins of the agent (revision 11, TASK-158):
    ``open`` (the count) and ``titles``. ``None`` leaves the field out: the
    agent has no pins, or the app could not read the pins.

    ``cost_day_start`` is the start of the budget day of ``cost_today_usd``
    (revision 24). ``None`` leaves the field out: the app does not know the cost.
    """
    definition = agent.definition
    snapshot = {
        "id": agent.id,
        "name": agent.name,
        "enabled": agent.enabled,
        "version": agent.version,
        "assist": definition.assist.enabled,
        # The control entities replace the old outputs (TASK-248.1).
        "has_outputs": bool(definition.tools.ha.control.entities),
        "result_type": definition.result.type,
        "status": status,
        "running": running,
        "cost_today_usd": cost_today_usd,
        "last_result": None if last_result is None else dict(last_result),
    }
    if cost_day_start is not None:
        snapshot["cost_day_start"] = cost_day_start.isoformat()
    if outputs is not None:
        snapshot["outputs"] = list(outputs)
        if devices is not None:
            snapshot["devices"] = [dict(d) for d in devices]
    if inputs is not None:
        snapshot["inputs"] = list(inputs)
    if budgets is not None:
        snapshot["budgets"] = [dict(b) for b in budgets]
    for key, value in (durations or {}).items():
        snapshot[key] = None if value is None else dict(value)
    if pins is not None and has(definition, Feature.PINS):
        snapshot[PINS] = dict(pins)
    return snapshot


@dataclass(frozen=True, slots=True)
class InputCommand:
    """A parsed ``input`` command (revision 4, TASK-83). ``user_name`` is the
    HA name of the user (revision 20): one line of data, or ``None``."""

    agent_id: str
    key: str
    value: Any
    user_id: str | None
    context_id: str | None
    user_name: str | None = None
    # Revision 23: the unit of a number or a temperature as the integration
    # sent it, in a tuple. ``None``: the command names no unit.
    unit: tuple[str | None] | None = None


_INPUT_KEY = re.compile(r"[a-z][a-z0-9_]{0,47}")
_HA_ID = re.compile(r"[A-Za-z0-9_\-]{1,64}")


def _ha_id(msg: Mapping[str, Any], name: str) -> str | None:
    value = msg.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not _HA_ID.fullmatch(value):
        raise LinkError(INVALID_MESSAGE, f"{name!r} must be an HA ID or null")
    return value


def parse_input(msg: Mapping[str, Any]) -> InputCommand:
    """Parse an ``input`` command. Raise ``LinkError`` if it is not valid.
    The app checks the value against the spec of the input later."""
    agent_id = msg.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id:
        raise LinkError(INVALID_MESSAGE, "'agent_id' must be a text")
    key = msg.get("key")
    if not isinstance(key, str) or not _INPUT_KEY.fullmatch(key):
        raise LinkError(INVALID_MESSAGE, "'key' must be an input key")
    value = msg.get("value")
    if value is not None and not isinstance(value, bool | int | float | str | dict):
        raise LinkError(
            INVALID_MESSAGE,
            "'value' must be null, a bool, a number, a text or an object",
        )
    if isinstance(value, dict) and len(json.dumps(value)) > MAX_INPUT_BYTES:
        raise LinkError(
            INVALID_MESSAGE, f"'value' has at most {MAX_INPUT_BYTES} bytes as JSON"
        )
    user_id = _ha_id(msg, "user_id")
    name = msg.get("user_name")
    if name is not None and not isinstance(name, str):
        raise LinkError(INVALID_MESSAGE, "'user_name' must be a text or null")
    # A name with no user ID names nobody.
    user_name = clean_name(name, user_id) if name and user_id else None
    unit = msg.get("unit")
    if unit is not None and not isinstance(unit, str):
        raise LinkError(INVALID_MESSAGE, "'unit' must be a text or null")
    return InputCommand(
        agent_id,
        key,
        value,
        user_id,
        _ha_id(msg, "context_id"),
        user_name,
        (unit,) if "unit" in msg else None,
    )
