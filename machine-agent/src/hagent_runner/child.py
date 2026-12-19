"""The process of one repository (design-machine 20.2).

Usage::

    python -m hagent_runner.child --repo NAME [--config PATH] [--once ID]

The child runs in the Python 3.14 environment of the repository. It:

1. reads ``agent.toml``, ``GET /self`` (the agent ID) and the time zone of
   HA (``GET /ha/api/config``);
2. puts ``<repo>/src`` first on the path, adds the client library when the
   environment has none, installs the transport (``_hagent_channel``) and
   imports the entry function;
3. declares the managed devices and outputs of ``agent.toml`` under the
   output prefix, and the output of the testing switch;
4. runs the time triggers, the event triggers and, with ``inbox = true``,
   the inbox. Each of them puts a job into one queue. The main thread runs
   one job at a time, as the worker of the code harness does.

The working folder of ``handle()`` is the working tree, as in the code
harness (``/repo``), so ``state/`` keeps its place.

``--once ID`` runs the trigger ``ID`` one time now and stops: a check of a
port, with no timer and no inbox.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import logging
import os
import signal
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hagent_runner import config as config_module
from hagent_runner import spec as spec_module
from hagent_runner.channel import ChannelError, Http, SocketHttp
from hagent_runner.config import Config, Repo
from hagent_runner.radio import EVENTS, RadioStream
from hagent_runner.spec import AgentSpec, Trigger
from hagent_runner.transport import Options, OwnContexts, Transport
from hagent_runner.triggers import (
    MAX_CHANGES,
    Change,
    EventTriggers,
    RadioTriggers,
    TimeTriggers,
    context_of,
    event_payload,
    radio_kinds,
    schedule_payload,
)
from hagent_runner.ws import HaSocket

_LOG = logging.getLogger("hagent_runner")


def _try_import(name: str) -> object | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _is_client(module: object | None) -> bool:
    """A real package has a file. A namespace package (a plain folder) has
    none."""
    return module is not None and getattr(module, "__file__", None) is not None


RESULT_KEYS = frozenset({"outputs", "response", "attention", "log"})
INBOX_WAIT = 60
# The wait before the radio trigger feed starts again after an error; it
# doubles up to the maximum.
RADIO_RETRY = 1.0
RADIO_MAX_RETRY = 60.0
INBOX_LEASE = 600
# The kind of invocation of each cause of a trigger item (section 7.1). A
# review keeps the source schedule, as in the app.
TRIGGER_KINDS = {
    "schedule": "schedule",
    "event": "event",
    "input": "input",
    "review": "schedule",
}
CHAT_REPLY = (
    "This machine runs code-agent repositories with the code-agent runner. "
    "The runner has no chat: it does not answer operator messages."
)


@dataclass(slots=True)
class Job:
    """One invocation that waits in the queue."""

    kind: str
    data: dict[str, Any]
    caller: dict[str, Any] = field(default_factory=dict)
    text: str | None = None
    result_schema: dict[str, Any] | None = None
    invocation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    merge_key: str | None = None
    item: dict[str, Any] | None = None
    started: bool = False


@dataclass(slots=True)
class Outcome:
    """The end of one invocation: the checked result, or the error."""

    result: dict[str, Any] | None = None
    error: str | None = None


class StartError(RuntimeError):
    """The repository must not start."""


def read_commit(repo: Path) -> str | None:
    """The commit of ``HEAD`` from the files of ``.git``. The image has no
    git, so the child reads the files."""
    git = repo / ".git"
    try:
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref: "):
            return head or None
        ref = head[5:]
        path = git / ref
        if path.is_file():
            return path.read_text().strip() or None
        packed = git / "packed-refs"
        if packed.is_file():
            for line in packed.read_text().splitlines():
                sha, _, name = line.partition(" ")
                if name == ref:
                    return sha
    except OSError:
        return None
    return None


def plain_result(value: Any) -> dict[str, Any]:
    """The JSON form of the return value of ``handle()``: a ``Result``, a
    mapping or ``None`` (design-code-first 9.1)."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        value = dump(mode="json")
    if value is None:
        return {"outputs": {}}
    if not isinstance(value, Mapping):
        msg = (
            f"the entry function returned a {type(value).__qualname__}; it must "
            "return a Result, a mapping or None"
        )
        raise TypeError(msg)
    unknown = sorted(set(value) - RESULT_KEYS)
    if unknown:
        msg = f"the result has unknown fields: {', '.join(map(str, unknown))}"
        raise TypeError(msg)
    outputs = value.get("outputs") or {}
    if not isinstance(outputs, Mapping):
        msg = "outputs of the result takes a mapping"
        raise TypeError(msg)
    result = dict(value)
    result["outputs"] = dict(outputs)
    json.dumps(result, allow_nan=False)
    return result


class Child:
    """The runner of one repository."""

    def __init__(
        self,
        config: Config,
        repo: Repo,
        http: Http | None = None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        connect_ws: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config
        self.repo = repo
        self.http = http or SocketHttp()
        self.clock = clock
        self.connect_ws = connect_ws if connect_ws is not None else HaSocket
        self.spec = AgentSpec()
        self.agent_id = ""
        self.zone: tzinfo = UTC
        self.own = OwnContexts()
        state = config.state_dir(repo)
        record = state / "service_calls.jsonl" if repo.testing else None
        self.transport = Transport(
            self.http,
            Options(
                output_prefix=repo.output_prefix,
                testing=repo.testing,
                testing_output=repo.testing_output,
                record_file=record,
                label=repo.name,
            ),
            ha_socket=self._socket,
            own=self.own,
        )
        self.function: Callable[[Any], Any] | None = None
        self.parse: Callable[[Any], Any] | None = None
        self._jobs: list[Job] = []
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._ws: Any = None
        self._ws_lock = threading.Lock()
        self._connect_lock = threading.Lock()
        self._loop = asyncio.new_event_loop()
        self._timers: TimeTriggers | None = None
        self._events: EventTriggers | None = None
        self._radio: RadioTriggers | None = None
        self._radio_stream: RadioStream | None = None
        # The socket of the radio events; ``None`` is the channel socket.
        self.radio_socket: str | None = None
        self.radio_retry = RADIO_RETRY

    # ------------------------------------------------------------ start

    def prepare(self) -> None:
        """Read the repository and the agent, import the entry function and
        declare the outputs."""
        self.spec = spec_module.load(self.repo.path)
        for note in self.spec.notes:
            _LOG.warning("%s: %s", self.repo.name, note)
        facts = self.http.request("GET", "/self")
        self.agent_id = str((facts or {}).get("agent_id") or "")
        if self.repo.testing:
            self._check_testing_level()
        # A radio trigger has no own writes.
        self.transport.options.event_triggers = any(
            t.type == "event" and not t.spec.get("radio_events")
            for t in self.code_triggers()
        )
        self.zone = self._time_zone()
        self._import()
        self._declare()

    def _check_testing_level(self) -> None:
        """A testing repository starts only at the HA level ``read``. The
        testing switch records each service call of the repository, but the
        default agent of the machine has the same scope."""
        scope = self.http.request("GET", "/self/scope")
        level = (scope or {}).get("level") if isinstance(scope, dict) else None
        if level != "read":
            msg = (
                f"repo {self.repo.name} has testing = true, but the HA level of "
                f"the agent is {level!r}: set the level read first"
            )
            raise StartError(msg)

    def _time_zone(self) -> tzinfo:
        try:
            ha = self.http.request("GET", "/ha/api/config")
            name = (ha or {}).get("time_zone")
            return ZoneInfo(str(name)) if name else UTC
        except (ChannelError, ZoneInfoNotFoundError, ValueError) as err:
            _LOG.warning("no HA time zone (%s): cron uses UTC", err)
            return UTC

    def _import(self) -> None:
        src = str(self.repo.path / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        # ``python -m`` puts the start folder on the path. The service starts
        # in ``/``, and ``/hagent`` is the metadata folder of the machine: a
        # folder with no ``__init__.py`` imports as an empty namespace
        # package. So the start folder goes, and a namespace package does not
        # count as the client library.
        start = str(Path.cwd())
        sys.path[:] = [p for p in sys.path if p not in ("", start) or p == src]
        if not _is_client(_try_import("hagent")):
            sys.modules.pop("hagent", None)
            sys.path.append(str(self.config.client))
            if not _is_client(importlib.import_module("hagent")):
                msg = f"no client library hagent in {self.config.client}"
                raise ImportError(msg)
        self.transport.install()
        os.chdir(self.repo.path)
        module_name, _, name = self.spec.entry.partition(":")
        function = getattr(importlib.import_module(module_name), name)
        if not callable(function):
            msg = f"{self.spec.entry} is not callable"
            raise TypeError(msg)
        self.function = function
        if self.spec.typed:
            self.parse = importlib.import_module("hagent.types").parse_invocation

    def _declare(self) -> None:
        """``PUT /outputs/devices/<key>`` and ``PUT /outputs/<key>`` with the
        output prefix. A device key gets the prefix too, and so does the
        ``device`` field of an output."""
        put = self.http.request
        for key, device in self.spec.devices.items():
            put("PUT", f"/outputs/devices/{quote(self._key(key), safe='')}", device)
        for key, output in self.spec.outputs.items():
            body = dict(output)
            if isinstance(body.get("device"), str):
                body["device"] = self._key(body["device"])
            put("PUT", f"/outputs/{quote(self._key(key), safe='')}", body)
        if self.repo.testing:
            key = self._key(self.repo.testing_output)
            put(
                "PUT",
                f"/outputs/{quote(key, safe='')}",
                {"name": f"{self.repo.name} service calls", "platform": "sensor"},
            )
            self.config.state_dir(self.repo).mkdir(parents=True, exist_ok=True)

    def _key(self, key: str) -> str:
        return f"{self.repo.output_prefix}{key}"

    def _item_id(self, trigger: Trigger) -> str:
        return f"{self.repo.name}/{trigger.id}"

    def code_triggers(self) -> list[Trigger]:
        return [t for t in self.spec.triggers if t.deliver == "code"]

    # ------------------------------------------------------------ queue

    def put(self, job: Job) -> None:
        """Add a job. A job of a trigger merges into a waiting job of the
        same trigger, as the app merges them (``concurrency.coalesce``)."""
        with self._cond:
            if job.merge_key is not None:
                for waiting in self._jobs:
                    if waiting.merge_key == job.merge_key and not waiting.started:
                        _merge(waiting, job)
                        return
            self._jobs.append(job)
            self._cond.notify()

    def _take(self, timeout: float) -> Job | None:
        with self._cond:
            if not self._jobs:
                self._cond.wait(timeout)
            if not self._jobs:
                return None
            job = self._jobs.pop(0)
            job.started = True
            return job

    # ------------------------------------------------------------ triggers

    def fire_time(self, trigger: Trigger, due: datetime) -> None:
        data, caller = schedule_payload(trigger, self._item_id(trigger), due, 1)
        self.put(Job("schedule", data, caller, merge_key=f"time:{trigger.id}"))

    def fire_event(self, trigger: Trigger, changes: list[Change]) -> None:
        events = self._events
        debounce = events.effective_debounce(trigger) if events else 0.0
        data, caller = event_payload(trigger, self._item_id(trigger), changes, debounce)
        self.put(Job("event", data, caller, merge_key=f"event:{trigger.id}"))

    def fire_radio(self, trigger: Trigger, changes: list[Change], count: int) -> None:
        """Queue one delivery of a radio trigger: ``changes`` holds the
        newest events, ``count`` counts all of them."""
        radio = self._radio
        debounce = radio.effective_debounce(trigger) if radio else 0.0
        data, caller = event_payload(
            trigger, self._item_id(trigger), changes, debounce, count
        )
        self.put(Job("event", data, caller, merge_key=f"event:{trigger.id}"))

    def _radio_refused(self, err: ChannelError) -> None:
        """The channel refused the radio events (for example the operator
        turned off ``tools.radio``): the pending events never fire."""
        _LOG.warning("%s: radio triggers wait: %s", self.repo.name, err)
        if self._radio is not None:
            self._radio.drop()

    def _watch_radio(self) -> None:
        """Feed the radio triggers from ``/radio/events``. The stream
        connects again after each failure (``RadioStream``); a refusal of
        the scope waits and drops the pending events. ``present`` gives no
        fire: a trigger fires on a change only. An error that leaves the
        stream starts it again after a wait, until ``stop``: the triggers
        must not stop for good."""
        stream, radio = self._radio_stream, self._radio
        if stream is None or radio is None:
            return
        wait = self.radio_retry
        while not (self._stop.is_set() or stream.stop.is_set()):
            try:
                for event in stream.events():
                    wait = self.radio_retry
                    self._radio_item(radio, event)
            except Exception:
                _LOG.exception("%s: the radio trigger feed failed", self.repo.name)
            if self._stop.wait(wait):
                return
            wait = min(wait * 2, RADIO_MAX_RETRY)

    def _radio_item(self, radio: RadioTriggers, event: Mapping[str, Any]) -> None:
        if event["event"] == "radio" and isinstance(event["data"], dict):
            radio.feed(event["data"])
        elif event["event"] == "dropped":
            # The channel dropped events for a slow reader: the triggers
            # miss them.
            _LOG.warning(
                "%s: the channel dropped %s radio events",
                self.repo.name,
                (event.get("data") or {}).get("count"),
            )

    def _is_own(self, event: Mapping[str, Any]) -> bool:
        return context_of(event) in self.own

    def _on_ws_event(self, _ident: int, event: dict[str, Any]) -> None:
        if self._events is not None:
            self._events.feed(event)

    def _socket(self) -> Any:
        """The HA WebSocket for service calls, or ``None``: the transport
        then uses REST."""
        # One lock over the check, the connect and the subscribe: two
        # threads must not open two sockets (each event would come twice).
        with self._connect_lock:
            ws = self._ws
            if ws is not None and not ws.closed:
                return ws
            try:
                ws = self.connect_ws(self._on_ws_event)
            except ChannelError as err:
                _LOG.warning("no HA WebSocket (%s): service calls use REST", err)
                return None
            if not self._subscribe(ws):
                # A failed subscribe (for example ha_unavailable while the
                # app starts) closes the socket: _watch_ws then connects and
                # subscribes again with its back-off.
                ws.close()
                return None
            with self._ws_lock:
                self._ws = ws
            return ws

    def _subscribe(self, ws: Any) -> bool:
        """Subscribe to the event types of the event triggers. Return False
        when one subscribe fails."""
        if self._events is None:
            return True
        for event_type in self._events.event_types():
            try:
                ws.subscribe({"type": "subscribe_events", "event_type": event_type})
            except ChannelError as err:
                _LOG.warning("cannot subscribe to %s: %s", event_type, err)
                return False
        return True

    def _watch_ws(self) -> None:
        """Keep the HA WebSocket of the event triggers open."""
        wait = 1.0
        while not self._stop.is_set():
            ws = self._socket()
            if ws is None:
                self._stop.wait(wait)
                wait = min(60.0, wait * 2)
                continue
            wait = 1.0
            while not ws.closed and not self._stop.is_set():
                self._stop.wait(1.0)

    # ------------------------------------------------------------ inbox

    def _inbox_loop(self) -> None:
        while not self._stop.is_set():
            try:
                answer = self.http.request(
                    "GET",
                    "/inbox",
                    query={"wait": INBOX_WAIT, "lease": INBOX_LEASE, "limit": 20},
                    timeout=INBOX_WAIT + 15,
                )
            except ChannelError as err:
                _LOG.warning("the inbox read failed: %s", err)
                self._stop.wait(5.0)
                continue
            for item in (answer or {}).get("items") or []:
                if isinstance(item, dict):
                    self.take_item(item)

    def take_item(self, item: dict[str, Any]) -> None:
        """Turn one inbox item into a job, or answer it at once."""
        kind = item.get("kind")
        data = item.get("data") or {}
        ident = str(item.get("id"))
        if kind == "invocation":
            self.put(
                Job(
                    "call",
                    dict(data.get("data") or {}),
                    {"source": data.get("source")},
                    text=data.get("text"),
                    result_schema=data.get("result_schema"),
                    invocation_id=str(item.get("invocation_id") or ident),
                    item=item,
                )
            )
        elif kind == "trigger":
            cause = str(item.get("cause"))
            self.put(
                Job(
                    TRIGGER_KINDS.get(cause, "schedule"),
                    dict(data.get("data") or {}),
                    dict(data.get("trigger") or {}),
                    invocation_id=str(item.get("invocation_id") or ident),
                    item=item,
                )
            )
        elif kind == "peer":
            sender = data.get("sender") or {}
            peer = {
                "agent_id": sender.get("agent_id"),
                "agent_name": sender.get("name"),
            }
            self.put(
                Job(
                    "peer",
                    {"peer": peer},
                    {"peer": peer},
                    text=data.get("text"),
                    invocation_id=str(item.get("invocation_id") or ident),
                    item=item,
                )
            )
        else:
            if kind == "message":
                self._post(CHAT_REPLY, in_reply_to=ident)
            _LOG.info("inbox item %s (%s) has no code invocation", ident, kind)
            self._ack(ident)

    def _post(self, text: str, **fields: Any) -> None:
        try:
            body = {"text": text, **{k: v for k, v in fields.items() if v}}
            self.http.request("POST", "/messages", body)
        except ChannelError as err:
            _LOG.warning("the message failed: %s", err)

    def _ack(self, ident: str) -> None:
        try:
            self.http.request("POST", "/inbox/ack", {"ids": [ident]})
        except ChannelError as err:
            _LOG.warning("the ack of %s failed: %s", ident, err)

    def _renew(self, ident: str, done: threading.Event) -> None:
        while not done.wait(INBOX_LEASE / 2):
            try:
                self.http.request(
                    "POST",
                    f"/inbox/{quote(ident, safe='')}/lease",
                    {"seconds": INBOX_LEASE},
                )
            except ChannelError as err:
                _LOG.warning("the lease of %s failed: %s", ident, err)

    # ------------------------------------------------------------ run

    def invocation(self, job: Job) -> dict[str, Any]:
        """The invocation data of the code harness (``contract.invocation_data``)."""
        trigger = job.data.get("trigger")
        instructions = (
            trigger.get("instructions") if isinstance(trigger, dict) else None
        )
        return {
            "id": job.invocation_id,
            "agent_id": self.agent_id,
            "kind": job.kind,
            "now": self.clock().isoformat(),
            "mode": "live",
            "commit": {"sha": read_commit(self.repo.path), "dirty": False},
            "text": job.text,
            "instructions": instructions if isinstance(instructions, str) else None,
            "data": self._data(job),
            "caller": dict(job.caller),
            "result_schema": job.result_schema,
            "inputs": {},
        }

    @staticmethod
    def _data(job: Job) -> dict[str, Any]:
        """``data`` of the invocation, with ``text`` as the router adds it
        (``InvocationRequest.turn_data``)."""
        data = dict(job.data)
        if job.text is not None:
            data["text"] = job.text
        return data

    def run_job(self, job: Job) -> Outcome:
        """Call ``handle()`` for one job, publish the outputs of the result
        and close the inbox item."""
        ident = None if job.item is None else str(job.item.get("id"))
        done = threading.Event()
        if ident is not None:
            threading.Thread(
                target=self._renew, args=(ident, done), daemon=True
            ).start()
        try:
            outcome = self._call(job)
        finally:
            done.set()
        if ident is not None:
            self._close_item(job, ident, outcome)
        return outcome

    def _call(self, job: Job) -> Outcome:
        if self.function is None:
            return Outcome(error="the entry function is not imported")
        argument: Any = self.invocation(job)
        self.transport.invocation_id = job.invocation_id
        started = time.monotonic()
        try:
            if self.parse is not None:
                argument = self.parse(argument)
            value = self.function(argument)
            if inspect.isawaitable(value):
                value = self._loop.run_until_complete(value)
            result = plain_result(value)
            if result["outputs"]:
                self.transport.set_outputs(result["outputs"])
        except Exception as err:
            _LOG.exception(
                "%s: %s %s failed", self.repo.name, job.kind, job.invocation_id
            )
            return Outcome(error=f"{type(err).__qualname__}: {err}")
        finally:
            self.transport.invocation_id = None
        if result.get("attention"):
            self._post(self.transport.mark(str(result["attention"])))
        _LOG.info(
            "%s: %s %s ended in %.2f s%s",
            self.repo.name,
            job.kind,
            job.invocation_id,
            time.monotonic() - started,
            f" log={json.dumps(result['log'])[:500]}" if result.get("log") else "",
        )
        return Outcome(result=result)

    def _close_item(self, job: Job, ident: str, outcome: Outcome) -> None:
        if (
            job.kind != "call"
            or job.item is None
            or job.item.get("kind") != "invocation"
        ):
            self._ack(ident)
            return
        if outcome.result is None:
            # No result: the item expires at its deadline, and the
            # invocation ends with the fallback of the definition.
            return
        try:
            self.http.request(
                "POST",
                f"/inbox/{quote(ident, safe='')}/result",
                {"result": outcome.result.get("response")},
            )
        except ChannelError as err:
            _LOG.warning("the result of %s failed: %s", ident, err)

    def start_sources(self) -> None:
        """Start the timers, the event triggers and the inbox reader."""
        triggers = self.code_triggers()
        times = [t for t in triggers if t.type == "time"]
        radios = [t for t in triggers if t.spec.get("radio_events")]
        events = [
            t for t in triggers if t.type == "event" and not t.spec.get("radio_events")
        ]
        if times:
            self._timers = TimeTriggers(times, self.zone, self.fire_time, self.clock)
            self._timers.start()
        if events:
            self._events = EventTriggers(
                events,
                self.repo.debounce_seconds,
                self.fire_event,
                self._is_own,
                busy=self.own.busy,
            )
            self.own.on_idle.append(self._events.release)
            threading.Thread(target=self._watch_ws, daemon=True).start()
        if radios:
            self._radio = RadioTriggers(
                radios, self.repo.debounce_seconds, self.fire_radio
            )
            self._radio_stream = RadioStream(
                EVENTS,
                {"kind": radio_kinds(radios)},
                keep_on_refusal=True,
                socket=self.radio_socket,
                on_refusal=self._radio_refused,
            )
            threading.Thread(target=self._watch_radio, daemon=True).start()
        if self.repo.inbox:
            threading.Thread(target=self._inbox_loop, daemon=True).start()

    def run(self) -> None:
        """Run jobs until ``stop``."""
        self.start_sources()
        while not self._stop.is_set():
            job = self._take(1.0)
            if job is not None:
                self.run_job(job)

    def stop(self) -> None:
        self._stop.set()
        if self._timers is not None:
            self._timers.stop()
        if self._events is not None:
            self._events.stop()
        if self._radio_stream is not None:
            self._radio_stream.close()
        if self._radio is not None:
            self._radio.stop()
        with self._ws_lock:
            ws = self._ws
        if ws is not None:
            ws.close()
        with self._cond:
            self._cond.notify_all()

    def once(self, trigger_id: str) -> Outcome:
        """Run the trigger ``trigger_id`` one time now."""
        for trigger in self.spec.triggers:
            if trigger.id != trigger_id:
                continue
            if trigger.type == "time":
                data, caller = schedule_payload(
                    trigger, self._item_id(trigger), self.clock(), 1
                )
                return self.run_job(Job("schedule", data, caller))
            data, caller = event_payload(trigger, self._item_id(trigger), [], 0.0)
            return self.run_job(Job("event", data, caller))
        msg = f"agent.toml has no trigger {trigger_id!r}"
        raise KeyError(msg)


def _merge(waiting: Job, new: Job) -> None:
    """Merge a new trigger job into a waiting one."""
    if waiting.kind == "schedule":
        for key in ("schedule", "trigger"):
            block = waiting.data.get(key)
            if isinstance(block, dict):
                block["missed_count"] = int(block.get("missed_count", 1)) + 1
        return
    name = "changes" if "changes" in waiting.data else "events"
    merged = list(waiting.data.get(name) or []) + list(new.data.get(name) or [])
    waiting.data[name] = merged[-MAX_CHANGES:]
    waiting.data["count"] = int(waiting.data.get("count", 0)) + int(
        new.data.get("count", 0)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hagent_runner.child")
    parser.add_argument("--config", default=str(config_module.DEFAULT_CONFIG))
    parser.add_argument("--repo", required=True)
    parser.add_argument("--once")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format=f"%(levelname)s {args.repo}: %(message)s"
    )
    config = config_module.load(Path(args.config))
    child = Child(config, config.repo(args.repo))
    try:
        child.prepare()
    except StartError as err:
        # The supervisor starts the child again after its back-off.
        _LOG.error("%s", err)
        return 2
    if args.once:
        outcome = child.once(args.once)
        print(json.dumps({"result": outcome.result, "error": outcome.error}))
        return 0 if outcome.error is None else 1
    signal.signal(signal.SIGTERM, lambda *_: child.stop())
    child.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
