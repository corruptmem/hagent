"""The tools of the client library on the machine channel.

The client library sends each call through the module ``_hagent_channel``
when ``sys.modules`` holds it (``hagent._call.send``). The bootstrap of the
code harness puts it there. The runner puts its own module there
(``Transport.install``), so the repository code and the library stay
unchanged.

Each tool maps to a channel path, and the channel runs the scope check
(design-machine sections 5.2 and 5.3). The runner adds no second policy.
The results have the shapes of the code harness tools:

| Tool | Channel |
|---|---|
| ``ha.get_state`` | ``GET /ha/api/states/<id>`` for each entity |
| ``ha.get_history`` | ``GET /ha/api/history/period/<start>`` |
| ``ha.get_statistics`` | ``recorder/statistics_during_period`` on the HA WebSocket |
| ``ha.find_entities`` | ``GET /ha/api/states`` (the read scope) |
| ``ha.call_service`` | ``call_service`` on the HA WebSocket (else REST) |
| ``output.set`` | ``POST /outputs/<prefix><key>/value`` for each key |
| ``self.pin`` | ``POST /messages`` with ``pin``, or ``POST /messages/<id>/pin`` |
| ``self.unpin`` | ``DELETE /pins/<id>`` |
| ``self.list_pins`` | ``GET /pins`` |
| ``radio.list_scanners`` | ``GET /radio/scanners`` |
| ``radio.list_devices`` | ``GET /radio/devices`` with the filters as the query |
| ``radio.get_device`` | ``GET /radio/devices/<address>`` |
| ``radio.get_history`` | ``GET /radio/history`` with the arguments as the query |
| ``radio.list_present`` | ``GET /radio/present`` |
| ``hagent.radio_stream`` | ``GET /radio/stream``, ``GET /radio/events`` (SSE) |

Each other tool fails with ``no_machine_equivalent`` (``NO_EQUIVALENT``):
the knowledge stores, the LLM tools, the peer tools and the admin tools.
``operator.*`` fails with ``tool_removed``, as in the app.

**Testing switch.** With ``testing``, a service call without
``return_response`` goes to no HA service. The runner writes it as a value
of the output ``<prefix><testing_output>`` and returns the result of a
recorded call of the code harness (a new context ID, no response). A call
with ``return_response`` is a read (a data-only or response-only service):
it goes to the channel, which refuses it when the scope does not permit
it.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
import types
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

from hagent_runner import radio
from hagent_runner.channel import ChannelError, Http

_LOG = logging.getLogger(__name__)

CHANNEL_MODULE = "_hagent_channel"
NO_EQUIVALENT = "no_machine_equivalent"
TOOL_REMOVED = "tool_removed"
DEFAULT_TESTING_OUTPUT = "service_calls"
# The limits of an output value (design section 11): a text state has at
# most 255 characters; the attributes have at most 14336 bytes as JSON (the
# HA bound less the room for the attributes of HA, TASK-253).
MAX_STATE_CHARS = 255
MAX_ATTRIBUTE_BYTES = 14336
STATE_TIMES = ("last_changed", "last_updated", "last_reported")
# The target keys of a service call. The REST body holds them beside the
# service data.
TARGET_KEYS = ("entity_id", "device_id", "area_id", "floor_id", "label_id")
_REMOVED = {"operator.ask", "operator.request_call"}
# The wait for a statistics read. A paged read takes longer than a service
# call, so not the 30 s of the socket. The channel stops its read after 60 s
# (``STATISTICS_LIMIT`` of ``hagent_app.machine.ha_api``): so the code gets the
# error of the channel. A test of the app checks the two values.
STATISTICS_TIMEOUT = 75.0
# The argument rules of ha.get_statistics in the code harness.
STATISTICS_PERIODS = ("5minute", "hour", "day", "week", "month")
MAX_STATISTIC_IDS = 50
_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
_MAX_ENTITY_ID = 255
# The HA WebSocket code of a scope refusal of the channel, and the hagent
# code of the code harness (design-machine 4.2).
_WS_CODES = {"unauthorized": "scope_denied"}


class ServiceCaller(Protocol):
    """A command on the HA WebSocket (``ws.HaSocket.command``)."""

    def command(self, message: dict[str, Any], timeout: float | None = None) -> Any:
        """Send one command and return its result."""
        ...


@dataclass(slots=True)
class Options:
    """The options of one repository (``config.Repo``)."""

    output_prefix: str = ""
    testing: bool = False
    testing_output: str = DEFAULT_TESTING_OUTPUT
    # A JSON Lines file of each recorded service call, or ``None``.
    record_file: Path | None = None
    # The name of the repository. Pins and chat texts get the mark
    # ``[<label>] ``, so that two repositories of one machine keep their
    # pins apart. Empty: no mark.
    label: str = ""
    # True when the repository has event triggers: a service call on REST
    # then gets a warning, because its state change cannot be marked own.
    event_triggers: bool = False


@dataclass(slots=True)
class OwnContexts:
    """The HA context IDs of the service calls and the output writes of this
    repository. An event trigger marks a state change with one of them as
    ``own``. Each repository has its own set: a write of another repository
    in the same machine is ``external``, as for two agents in the app."""

    limit: int = 1000
    ids: dict[str, None] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    # The service calls and output writes that wait for their answer. HA
    # can send the state change of a call before the answer with its
    # context ID (section 20.3).
    in_flight: int = 0
    # Called (outside the lock) each time ``in_flight`` drops to 0.
    on_idle: list[Callable[[], None]] = field(default_factory=list)

    def add(self, context_id: str) -> None:
        with self.lock:
            self.ids[context_id] = None
            while len(self.ids) > self.limit:
                del self.ids[next(iter(self.ids))]

    def __contains__(self, context_id: object) -> bool:
        with self.lock:
            return context_id in self.ids

    def busy(self) -> bool:
        """True while a call or a write of this repository waits for its
        answer."""
        with self.lock:
            return self.in_flight > 0

    @contextmanager
    def writing(self) -> Iterator[None]:
        """Count one call or write in flight. Add its context ID inside the
        block: the count drops after it, also when the call fails."""
        with self.lock:
            self.in_flight += 1
        try:
            yield
        finally:
            with self.lock:
                self.in_flight -= 1
                idle = self.in_flight == 0
                listeners = list(self.on_idle) if idle else []
            for listener in listeners:
                listener()


class ToolError(Exception):
    """A tool refused the call. The reply carries ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def no_equivalent(tool: str, what: str = "") -> ToolError:
    """The error of a library call with no machine equivalent."""
    detail = f" ({what})" if what else ""
    return ToolError(
        NO_EQUIVALENT,
        f"{tool}{detail} has no equivalent on the machine channel; the "
        "code-agent runner cannot run it",
    )


def _fail(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _timestamp(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _state(data: Mapping[str, Any]) -> dict[str, Any]:
    """A state of the channel in the form of ``ha.get_state``. HA before
    2024.3 sends no ``last_reported``: it is ``last_updated``, as in the
    state cache of the app."""
    updated = data.get("last_updated") or data.get("last_changed")
    return {
        "entity_id": data.get("entity_id"),
        "state": data.get("state"),
        "attributes": dict(data.get("attributes") or {}),
        "last_changed": data.get("last_changed") or updated,
        "last_updated": updated,
        "last_reported": data.get("last_reported") or updated,
    }


def _project(state: dict[str, Any], attributes: Any, times: bool) -> dict[str, Any]:
    if attributes is False:
        del state["attributes"]
    elif attributes is not True:
        keys = list(dict.fromkeys(attributes))
        state["attributes"] = {
            k: state["attributes"][k] for k in keys if k in state["attributes"]
        }
    if not times:
        for key in STATE_TIMES:
            del state[key]
    return state


def history_rows(answer: Any) -> dict[str, list[dict[str, Any]]]:
    """The REST history (a list for each entity) in the form of the
    WebSocket command ``history/history_during_period`` with
    ``minimal_response``, as ``ha.get_history`` of the code harness gives
    it: ``s`` (the state) and ``lu`` (the time in seconds), and ``lc`` when
    the full row has another ``last_changed``."""
    found: dict[str, list[dict[str, Any]]] = {}
    if not isinstance(answer, list):
        return found
    for rows in answer:
        if not isinstance(rows, list) or not rows:
            continue
        entity_id = None
        out: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            entity_id = entity_id or row.get("entity_id")
            changed = _timestamp(row.get("last_changed"))
            updated = _timestamp(row.get("last_updated")) or changed
            item: dict[str, Any] = {"s": row.get("state"), "lu": updated}
            if changed is not None and updated is not None and changed != updated:
                item["lc"] = changed
            out.append(item)
        if isinstance(entity_id, str) and out:
            found[entity_id] = out
    return found


def _statistic_ids(value: Any) -> list[str]:
    """The statistic IDs of ha.get_statistics, sorted and unique. The rules
    of the code harness: 1 to 50 entity IDs (an external statistic ID has a
    colon and fails)."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_STATISTIC_IDS:
        raise ToolError(
            "invalid_arguments",
            f"statistic_ids must be a list of 1 to {MAX_STATISTIC_IDS} entity IDs",
        )
    for item in value:
        if (
            not isinstance(item, str)
            or len(item) > _MAX_ENTITY_ID
            or not _ENTITY_ID.fullmatch(item)
        ):
            raise ToolError(
                "invalid_arguments",
                f"statistic_ids: {str(item)[:80]!r} is not an entity ID",
            )
    return sorted(set(value))


class Transport:
    """The ``_hagent_channel`` of one repository.

    ``call(tool, args)`` returns the reply of the code harness channel:
    ``{"ok": true, "data": ...}`` or ``{"ok": false, "error": {...}}``. A
    call works only while an invocation runs (``no_invocation``), as in the
    worker of the code harness.
    """

    def __init__(
        self,
        http: Http,
        options: Options | None = None,
        *,
        ha_socket: Callable[[], ServiceCaller | None] | None = None,
        own: OwnContexts | None = None,
    ) -> None:
        self.http = http
        self.options = options or Options()
        self.ha_socket = ha_socket
        self.own = own if own is not None else OwnContexts()
        self.invocation_id: str | None = None
        # The socket of the radio streams; ``None`` is the channel socket.
        self.stream_socket: str | None = None
        self.recorded: list[dict[str, Any]] = []
        self._seq = 0
        self._lock = threading.Lock()
        self._tools: dict[str, Callable[[dict[str, Any]], Any]] = {
            "ha.get_state": self._get_state,
            "ha.get_history": self._get_history,
            "ha.get_statistics": self._get_statistics,
            "ha.find_entities": self._find_entities,
            "ha.call_service": self._call_service,
            "output.set": self._output_set,
            "self.pin": self._pin,
            "self.unpin": self._unpin,
            "self.list_pins": self._list_pins,
            "radio.list_scanners": self._radio_scanners,
            "radio.list_devices": self._radio_devices,
            "radio.get_device": self._radio_device,
            "radio.get_history": self._radio_history,
            "radio.list_present": self._radio_present,
        }

    # ------------------------------------------------------------ module

    def install(self) -> types.ModuleType:
        """Put the module ``_hagent_channel`` into ``sys.modules``."""
        module = types.ModuleType(CHANNEL_MODULE)
        module.call = self.call  # type: ignore[attr-defined]
        module.stream = self.stream  # type: ignore[attr-defined]
        sys.modules[CHANNEL_MODULE] = module
        return module

    def output_key(self, key: str) -> str:
        """The channel key of an output key of the repository."""
        return f"{self.options.output_prefix}{key}"

    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0911 - one return for each failure
        """One call of the client library."""
        if self.invocation_id is None:
            return _fail(
                "no_invocation",
                "no invocation runs: a call must come from the entry function "
                "while it runs",
            )
        if tool in _REMOVED:
            return _fail(TOOL_REMOVED, f"{tool} is removed")
        handler = self._tools.get(tool)
        if handler is None:
            err = no_equivalent(tool)
            return _fail(err.code, err.message)
        try:
            return {"ok": True, "data": handler(dict(args))}
        except ToolError as err:
            return _fail(err.code, err.message)
        except ChannelError as err:
            return _fail(err.code, err.message)
        except Exception as err:
            _LOG.exception("the tool %s failed in the runner", tool)
            return _fail("call_failed", f"the runner failed: {err}")

    # ------------------------------------------------------------ radio

    def stream(
        self, path: str, filters: dict[str, Any], after: int | None = None
    ) -> Iterator[dict[str, Any]]:
        """A live radio stream of the client library (``hagent.radio_stream``,
        design-machine 5.13): ``/radio/stream`` or ``/radio/events``. It
        works only while the invocation that opened it runs, as ``call``.
        The checks run at the call; the stream checks the invocation again
        at each item and ends with ``no_invocation`` when it changed. Raise
        ``ToolError``."""
        invocation = self.invocation_id
        if invocation is None:
            msg = "no invocation runs: a stream must come from the entry function"
            raise ToolError("no_invocation", msg)
        if path not in {radio.RECORDS, radio.EVENTS}:
            raise ToolError("invalid_arguments", f"no radio stream at {path}")
        return self._stream(path, filters, after, invocation)

    def _stream(
        self, path: str, filters: dict[str, Any], after: int | None, invocation: str
    ) -> Iterator[dict[str, Any]]:
        source = radio.stream(path, filters, after=after, socket=self.stream_socket)
        try:
            for item in source:
                if self.invocation_id != invocation:
                    msg = "the invocation of the stream ended: open a new one"
                    raise ToolError("no_invocation", msg)
                yield item
        except ChannelError as err:
            raise ToolError(err.code, err.message) from None
        finally:
            close = getattr(source, "close", None)
            if close is not None:
                close()

    def _radio_scanners(self, _args: dict[str, Any]) -> Any:
        return self.http.request("GET", "/radio/scanners")

    def _radio_devices(self, args: dict[str, Any]) -> Any:
        return self.http.request("GET", "/radio/devices", None, radio_query(args))

    def _radio_device(self, args: dict[str, Any]) -> Any:
        # The route answers an unknown address with found: false, as the
        # tool does; not_found is an error (the agent does not exist).
        address = str(args.get("address", ""))
        return self.http.request("GET", f"/radio/devices/{quote(address, safe='')}")

    def _radio_history(self, args: dict[str, Any]) -> Any:
        return self.http.request("GET", "/radio/history", None, radio_query(args))

    def _radio_present(self, _args: dict[str, Any]) -> Any:
        return self.http.request("GET", "/radio/present")

    # ------------------------------------------------------------ HA

    def _get_state(self, args: dict[str, Any]) -> Any:
        value = args.get("entity_id")
        single = isinstance(value, str)
        ids = [value] if single else list(dict.fromkeys(value or []))
        states = []
        for entity_id in ids:
            try:
                data = self.http.request(
                    "GET", f"/ha/api/states/{quote(str(entity_id), safe='.')}"
                )
            except ChannelError as err:
                # The channel answers not_found for an unknown entity and for
                # an entity outside the read scope (section 5.2).
                if err.code != "not_found":
                    raise
                states.append({"entity_id": entity_id, "state": None})
                continue
            state = _state(data if isinstance(data, dict) else {})
            state["entity_id"] = entity_id
            states.append(
                _project(state, args.get("attributes", True), args.get("times", True))
            )
        return states[0] if single else {"states": states}

    def _get_history(self, args: dict[str, Any]) -> Any:
        if args.get("output_file") is not None:
            raise no_equivalent("ha.get_history", "output_file")
        ids = sorted(set(args.get("entity_ids") or []))
        query: dict[str, Any] = {
            "filter_entity_id": ",".join(ids),
            "minimal_response": "",
            "no_attributes": "",
            "significant_changes_only": "0",
        }
        if args.get("end") is not None:
            query["end_time"] = str(args["end"])
        start = quote(str(args["start"]), safe="")
        answer = self.http.request(
            "GET", f"/ha/api/history/period/{start}", None, query
        )
        rows = history_rows(answer)
        return {k: v for k, v in rows.items() if k in ids}

    def _get_statistics(self, args: dict[str, Any]) -> Any:
        """``recorder/statistics_during_period`` on the HA WebSocket. HA has
        no REST path for statistics, so there is no REST fallback. The
        channel refuses the whole call when one ID is outside the read
        scope, as the code harness does."""
        if args.get("output_file") is not None:
            raise no_equivalent("ha.get_statistics", "output_file")
        ids = _statistic_ids(args.get("statistic_ids"))
        period = args.get("period", "hour")
        if period not in STATISTICS_PERIODS:
            raise ToolError(
                "invalid_arguments",
                f"period must be one of {', '.join(STATISTICS_PERIODS)}",
            )
        message: dict[str, Any] = {
            "type": "recorder/statistics_during_period",
            "statistic_ids": ids,
            "start_time": str(args["start"]),
            "period": period,
        }
        if args.get("end") is not None:
            message["end_time"] = str(args["end"])
        caller = self.ha_socket() if self.ha_socket is not None else None
        if caller is None:
            raise ToolError(
                "ha_unavailable",
                "ha.get_statistics needs the HA WebSocket of the channel, and it "
                "does not connect",
            )
        try:
            answer = caller.command(message, timeout=STATISTICS_TIMEOUT)
        except ChannelError as err:
            if err.code == "unknown_command":
                # An app before TASK-241.3 has no statistics command.
                raise no_equivalent("ha.get_statistics") from None
            raise ToolError(_WS_CODES.get(err.code, err.code), err.message) from None
        if not isinstance(answer, dict):
            return {}
        return {k: v for k, v in answer.items() if k in ids}

    def _find_entities(self, args: dict[str, Any]) -> Any:
        if args.get("area_id") is not None:
            raise no_equivalent("ha.find_entities", "area_id")
        words = str(args.get("query") or "").lower().split()
        domain = args.get("domain")
        limit = int(args.get("limit") or 50)
        answer = self.http.request("GET", "/ha/api/states")
        found = []
        for data in sorted(
            (s for s in answer or [] if isinstance(s, dict)),
            key=lambda s: str(s.get("entity_id")),
        ):
            entity_id = str(data.get("entity_id"))
            if domain and entity_id.split(".", 1)[0] != domain:
                continue
            name = (data.get("attributes") or {}).get("friendly_name")
            text = f"{entity_id} {name or ''}".lower()
            if words and not all(w in text for w in words):
                continue
            state = _state(data)
            found.append(
                {
                    "entity_id": entity_id,
                    "name": name,
                    "state": state["state"],
                    "last_reported": state["last_reported"],
                }
            )
            if len(found) >= limit:
                break
        return found

    def _call_service(self, args: dict[str, Any]) -> Any:
        domain = str(args["domain"])
        service = str(args["service"])
        target = dict(args.get("target") or {})
        data = dict(args.get("data") or {})
        response_wanted = bool(args.get("return_response"))
        if self.options.testing:
            # Each call, also one with return_response: a response-only
            # service can change HA too (the dry run of the code harness
            # records it unless it is on the read allowlist).
            return self._record(domain, service, target, data, response_wanted)
        caller = self.ha_socket() if self.ha_socket is not None else None
        if caller is not None:
            message: dict[str, Any] = {
                "type": "call_service",
                "domain": domain,
                "service": service,
                "service_data": data,
            }
            if target:
                message["target"] = target
            if response_wanted:
                message["return_response"] = True
            with self.own.writing():
                result = caller.command(message)
                result = result if isinstance(result, dict) else {}
                context = result.get("context")
                context_id = context.get("id") if isinstance(context, dict) else None
                if isinstance(context_id, str):
                    self.own.add(context_id)
            return {"context_id": context_id, "response": result.get("response")}
        if self.options.event_triggers:
            _LOG.warning(
                "%s.%s goes over REST: its state change cannot be marked own, "
                "so an event trigger can fire on it",
                domain,
                service,
            )
        body = {**data, **target}
        query = {"return_response": ""} if response_wanted else None
        answer = self.http.request(
            "POST", f"/ha/api/services/{domain}/{service}", body, query
        )
        response = answer.get("service_response") if isinstance(answer, dict) else None
        return {"context_id": None, "response": response}

    def _record(
        self,
        domain: str,
        service: str,
        target: dict[str, Any],
        data: dict[str, Any],
        response_wanted: bool = False,
    ) -> Any:
        """Write a service call as an output value (the testing switch)."""
        with self._lock:
            self._seq += 1
            seq = self._seq
        # The context ID of the output write, if it passes. A failed write
        # changes nothing in HA, so a random ID matches no state change.
        context_id = uuid.uuid4().hex
        entry = {
            "at": _now(),
            "seq": seq,
            "invocation_id": self.invocation_id,
            "domain": domain,
            "service": service,
            "target": target,
            "data": data,
        }
        if response_wanted:
            entry["return_response"] = True
        self.recorded.append(entry)
        if self.options.record_file is not None:
            line = json.dumps(entry, ensure_ascii=False, sort_keys=True, default=str)
            with self.options.record_file.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        value, attributes = recorded_value(entry)
        key = self.output_key(self.options.testing_output)
        try:
            with self.own.writing():
                answer = self.http.request(
                    "POST",
                    f"/outputs/{quote(key, safe='')}/value",
                    {"value": value, "attributes": attributes},
                )
                written = answer.get("context_id") if isinstance(answer, dict) else None
                if isinstance(written, str):
                    self.own.add(written)
                    context_id = written
        except ChannelError as err:
            # A live call would not fail here (for example on the rate limit
            # of the outputs), so the code must not see this error. The
            # record file keeps the call.
            _LOG.warning("the record of %s.%s failed: %s", domain, service, err)
        return {"context_id": context_id, "response": None}

    # ------------------------------------------------------------ outputs

    def _output_set(self, args: dict[str, Any]) -> Any:
        values = dict(args.get("values") or {})
        attributes = dict(args.get("attributes") or {})
        return self.set_outputs(values, attributes)

    def set_outputs(
        self, values: Mapping[str, Any], attributes: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Write output values with the output prefix, in one transaction
        (``POST /outputs/values``): one bad value stores nothing. Return the
        result of ``output.set``: the changed and the confirmed keys."""
        attributes = attributes or {}
        unknown = sorted(set(attributes) - set(values))
        if unknown:
            raise ToolError(
                "invalid_arguments",
                f"attributes names keys that values does not set: {', '.join(unknown)}",
            )
        if not values:
            return {"changed": [], "confirmed": [], "at": _now()}
        names = {self.output_key(key): key for key in values}
        body: dict[str, Any] = {
            "values": {self.output_key(k): v for k, v in values.items()}
        }
        if attributes:
            body["attributes"] = {self.output_key(k): v for k, v in attributes.items()}
        with self.own.writing():
            answer = self.http.request("POST", "/outputs/values", body)
            answer = answer if isinstance(answer, dict) else {}
            context_id = answer.get("context_id")
            if isinstance(context_id, str):
                self.own.add(context_id)
        return {
            "changed": [names.get(k, k) for k in answer.get("changed") or []],
            "confirmed": [names.get(k, k) for k in answer.get("confirmed") or []],
            "at": str(answer.get("value_at") or _now()),
        }

    # ------------------------------------------------------------ pins

    def mark(self, text: str) -> str:
        """The text with the mark of the repository (``[<label>] ``)."""
        return f"[{self.options.label}] {text}" if self.options.label else text

    def _mine(self, pin: Any) -> bool:
        if not isinstance(pin, dict):
            return False
        if not self.options.label:
            return True
        return str(pin.get("title") or "").startswith(self.mark(""))

    def _pins(self) -> list[dict[str, Any]]:
        answer = self.http.request("GET", "/pins")
        pins = answer.get("pins") if isinstance(answer, dict) else None
        return [p for p in pins or [] if self._mine(p)]

    def _pin(self, args: dict[str, Any]) -> Any:
        title = self.mark(str(args["title"]))[:120]
        text = args.get("text")
        message_id = args.get("message_id")
        if (text is None) == (message_id is None):
            raise ToolError(
                "invalid_arguments", "give exactly one of text and message_id"
            )
        if text is not None:
            message = self.http.request(
                "POST", "/messages", {"text": text, "pin": True, "title": title}
            )
        else:
            message = self.http.request(
                "POST",
                f"/messages/{quote(str(message_id), safe='')}/pin",
                {"title": title},
            )
        message = message if isinstance(message, dict) else {}
        ident = message.get("id")
        # DELETE /pins/<id> takes the ID of the pin, not of the message.
        pin_id = next(
            (p.get("id") for p in self._pins() if p.get("message_id") == ident), None
        )
        return {"pin_id": pin_id, "message_id": ident, "title": title}

    def _unpin(self, args: dict[str, Any]) -> Any:
        pin_id = str(args["pin_id"])
        if not any(p.get("id") == pin_id for p in self._pins()):
            # A pin of another repository of the machine is not found here.
            raise ToolError("not_found", f"no open pin {pin_id} of this repository")
        self.http.request("DELETE", f"/pins/{quote(pin_id, safe='')}")
        return {"pin_id": pin_id, "unpinned": True}

    def _list_pins(self, _args: dict[str, Any]) -> Any:
        return {"pins": self._pins()}


def radio_query(args: Mapping[str, Any]) -> dict[str, str]:
    """The query of a radio route: each given argument as text. A time
    goes as ISO 8601 text and a flag as ``true`` or ``false``."""
    query: dict[str, str] = {}
    for key, value in args.items():
        if value is None:
            continue
        if isinstance(value, bool):
            query[key] = "true" if value else "false"
        elif isinstance(value, datetime):
            query[key] = value.isoformat()
        else:
            query[key] = str(value)
    return query


def recorded_value(entry: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The output value of a recorded service call.

    - The state is ``<domain>.<service>``, then the entity IDs of the target,
      at most ``MAX_STATE_CHARS`` characters.
    - The attributes are ``domain``, ``service``, ``target`` and ``data``
      (JSON texts), ``invocation_id``, ``seq`` (a counter of the runner, so
      that two equal calls are two changes) and ``at``. When the JSON form
      passes ``MAX_ATTRIBUTE_BYTES``, ``data`` and then ``target`` are cut,
      and ``truncated`` is true. The record file keeps the full call.
    """
    target = entry.get("target") or {}
    entities = target.get("entity_id") if isinstance(target, Mapping) else None
    if isinstance(entities, str):
        entities = [entities]
    state = f"{entry['domain']}.{entry['service']}"
    if isinstance(entities, list) and entities:
        state += " " + ",".join(str(e) for e in entities)
    if len(state) > MAX_STATE_CHARS:
        state = state[: MAX_STATE_CHARS - 1] + "…"
    attributes: dict[str, Any] = {
        "domain": entry["domain"],
        "service": entry["service"],
        "target": json.dumps(target, sort_keys=True, default=str),
        "data": json.dumps(entry.get("data") or {}, sort_keys=True, default=str),
        "invocation_id": entry.get("invocation_id"),
        "seq": entry.get("seq"),
        "at": entry.get("at"),
    }

    def size() -> int:
        return len(json.dumps(attributes, ensure_ascii=False).encode())

    for name in ("data", "target"):
        while size() > MAX_ATTRIBUTE_BYTES and attributes[name]:
            attributes["truncated"] = True
            text = str(attributes[name])
            attributes[name] = text[
                : max(0, len(text) - (size() - MAX_ATTRIBUTE_BYTES) - 8)
            ]
    return state, attributes
