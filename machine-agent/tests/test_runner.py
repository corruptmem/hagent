"""The code-agent runner (TASK-241.1): transport, triggers and config.

The client library needs Python 3.14, so these tests call the transport
directly. ``components/hagentd/tests/test_machine_runner.py`` runs the full path with
the client library and two repositories.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest

from hagent_runner import config as config_module
from hagent_runner import gitrepos
from hagent_runner import spec as spec_module
from hagent_runner.channel import ChannelError
from hagent_runner.child import Child, Job, StartError, plain_result, read_commit
from hagent_runner.cron import Cron, CronError
from hagent_runner.supervisor import plan
from hagent_runner.transport import (
    MAX_ATTRIBUTE_BYTES,
    NO_EQUIVALENT,
    STATISTICS_TIMEOUT,
    Options,
    OwnContexts,
    Transport,
    history_rows,
    recorded_value,
)
from hagent_runner.triggers import (
    Change,
    EventTriggers,
    context_of,
    event_payload,
    next_due,
    schedule_payload,
)

STATE = {
    "entity_id": "sensor.room_a_temperature",
    "state": "20.5",
    "attributes": {"unit_of_measurement": "°C", "friendly_name": "Room A"},
    "last_changed": "2026-12-12T10:00:00+00:00",
    "last_updated": "2026-12-12T10:05:00+00:00",
    "last_reported": "2026-12-12T10:06:00+00:00",
}


@dataclass
class FakeHttp:
    """The channel: records each request, answers from ``routes``."""

    routes: dict[str, Any] = field(default_factory=dict)
    calls: list[tuple[str, str, Any, Any]] = field(default_factory=list)
    writes: int = 0

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        query: dict[str, Any] | None = None,
        timeout: float = 0,
    ) -> Any:
        self.calls.append((method, path, body, query))
        answer = self.routes.get(f"{method} {path}")
        if answer is None:
            if method == "POST" and path == "/outputs/values":
                self.writes += 1
                return {
                    "changed": list(body["values"]),
                    "confirmed": [],
                    "value_at": "2026-12-12T10:00:00+00:00",
                    "context_id": f"out-{self.writes}",
                }
            if method == "POST" and path.startswith("/outputs/"):
                self.writes += 1
                return {
                    "changed": True,
                    "value_at": "2026-12-12T10:00:00+00:00",
                    "context_id": f"out-{self.writes}",
                }
            if method == "PUT":
                return {}
            raise ChannelError("not_found", f"{method} {path}", 404)
        if isinstance(answer, ChannelError):
            raise answer
        return answer

    def paths(self, method: str) -> list[str]:
        return [p for m, p, _, _ in self.calls if m == method]


@dataclass
class FakeSocket:
    """The HA WebSocket of the transport."""

    commands: list[dict[str, Any]] = field(default_factory=list)

    def command(self, message: dict[str, Any], timeout: float | None = None) -> Any:
        self.commands.append(message)
        return {"context": {"id": "ctx-1"}, "response": None}


def active(transport: Transport) -> Transport:
    transport.invocation_id = "inv-1"
    return transport


# ------------------------------------------------------------ transport


def test_get_state_shapes_and_unknown_entity() -> None:
    http = FakeHttp({"GET /ha/api/states/sensor.room_a_temperature": STATE})
    transport = active(Transport(http))
    one = transport.call("ha.get_state", {"entity_id": "sensor.room_a_temperature"})
    assert one == {"ok": True, "data": STATE}
    many = transport.call(
        "ha.get_state",
        {
            "entity_id": ["sensor.room_a_temperature", "sensor.unknown"],
            "attributes": ["unit_of_measurement"],
            "times": False,
        },
    )
    assert many["data"] == {
        "states": [
            {
                "entity_id": "sensor.room_a_temperature",
                "state": "20.5",
                "attributes": {"unit_of_measurement": "°C"},
            },
            # The channel answers not_found for an unknown entity and for
            # one outside the scope: the code harness shape is state null.
            {"entity_id": "sensor.unknown", "state": None},
        ]
    }


def test_scope_refusal_of_the_channel_passes_through() -> None:
    http = FakeHttp(
        {"GET /ha/api/states/sensor.x": ChannelError("scope_denied", "level none", 403)}
    )
    reply = active(Transport(http)).call("ha.get_state", {"entity_id": "sensor.x"})
    assert reply["error"]["code"] == "scope_denied"


def test_radio_tools_map_to_the_radio_routes() -> None:
    address = "AA:BB:CC:00:00:01"
    http = FakeHttp(
        {
            "GET /radio/scanners": {"scanners": [{"source": "scanner-a"}]},
            "GET /radio/devices": {"devices": []},
            f"GET /radio/devices/{quote(address, safe='')}": {"address": address},
            "GET /radio/history": {"rows": [], "gaps": [], "bucket_minutes": 5},
            "GET /radio/present": {"devices": [], "identities": []},
            f"GET /radio/devices/{quote('AA:BB:CC:00:00:99', safe='')}": {
                "found": False,
                "address": "AA:BB:CC:00:00:99",
            },
        }
    )
    transport = active(Transport(http))
    assert transport.call("radio.list_scanners", {})["data"]["scanners"]
    devices = transport.call(
        "radio.list_devices",
        {"resolved": False, "manufacturer": 76, "since": None},
    )
    assert devices == {"ok": True, "data": {"devices": []}}
    assert http.calls[-1][3] == {"resolved": "false", "manufacturer": "76"}
    one = transport.call("radio.get_device", {"address": address})
    assert one["data"] == {"address": address}
    missing = transport.call("radio.get_device", {"address": "AA:BB:CC:00:00:99"})
    assert missing["data"] == {"found": False, "address": "AA:BB:CC:00:00:99"}
    since = datetime(2026, 12, 18, 10, tzinfo=UTC)
    history = transport.call(
        "radio.get_history", {"device": address, "since": since, "limit": 10}
    )
    assert history["data"]["bucket_minutes"] == 5
    assert http.calls[-1][3] == {
        "device": address,
        "since": "2026-12-18T10:00:00+00:00",
        "limit": "10",
    }
    present = transport.call("radio.list_present", {})
    assert present["data"] == {"devices": [], "identities": []}


def test_a_missing_agent_on_a_radio_route_is_an_error() -> None:
    """M-2: the route answers an unknown address with found: false, so the
    runner passes a not_found error through: the agent does not exist."""
    address = "AA:BB:CC:00:00:01"
    http = FakeHttp(
        {
            f"GET /radio/devices/{quote(address, safe='')}": ChannelError(
                "not_found", "the agent does not exist", 404
            )
        }
    )
    reply = active(Transport(http)).call("radio.get_device", {"address": address})
    assert reply["error"]["code"] == "not_found"


def test_a_radio_scope_refusal_passes_through() -> None:
    http = FakeHttp(
        {"GET /radio/scanners": ChannelError("scope_denied", "tool_off: radio", 403)}
    )
    reply = active(Transport(http)).call("radio.list_scanners", {})
    assert reply["error"]["code"] == "scope_denied"


def test_call_needs_an_invocation() -> None:
    reply = Transport(FakeHttp()).call("ha.get_state", {"entity_id": "sensor.x"})
    assert reply["error"]["code"] == "no_invocation"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("knowledge.search", {"query": "x"}),
        ("knowledge.read", {"store_id": "s", "path": "p"}),
        (
            "ha.get_statistics",
            {"statistic_ids": ["sensor.x"], "start": "t", "output_file": "a.csv"},
        ),
        ("ha.admin_read", {"command": {}}),
        ("llm.decide", {"values": {}, "questions": []}),
        ("llm.ask", {"model": {}, "question": "q"}),
        ("peer.send", {"to": "x", "text": "hi"}),
        ("peer.list", {}),
        (
            "ha.get_history",
            {"entity_ids": ["sensor.x"], "start": "t", "output_file": "a.csv"},
        ),
        ("ha.find_entities", {"area_id": "room_a"}),
    ],
)
def test_no_machine_equivalent(tool: str, args: dict[str, Any]) -> None:
    http = FakeHttp()
    reply = active(Transport(http)).call(tool, args)
    assert reply["ok"] is False
    assert reply["error"]["code"] == NO_EQUIVALENT
    assert tool in reply["error"]["message"]
    assert http.calls == []


@dataclass
class StatsSocket:
    """The HA WebSocket with a statistics answer, or an error."""

    answer: Any = None
    error: ChannelError | None = None
    commands: list[dict[str, Any]] = field(default_factory=list)
    timeouts: list[float | None] = field(default_factory=list)

    def command(self, message: dict[str, Any], timeout: float | None = None) -> Any:
        self.commands.append(message)
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        return self.answer


def test_get_statistics_uses_the_websocket_command() -> None:
    rows = [{"start": 1765238400000, "mean": 20.5}]
    ws = StatsSocket({"sensor.room_a_temperature": rows, "sensor.not_asked": rows})
    http = FakeHttp()
    transport = active(Transport(http, ha_socket=lambda: ws))
    reply = transport.call(
        "ha.get_statistics",
        {
            "statistic_ids": ["sensor.room_a_temperature", "sensor.room_a_temperature"],
            "start": "2026-12-09T00:00:00+00:00",
            "end": "2026-12-10T00:00:00+00:00",
            "period": "day",
        },
    )
    # The shape of the code harness: the HA rows for each asked ID.
    assert reply == {"ok": True, "data": {"sensor.room_a_temperature": rows}}
    assert ws.commands == [
        {
            "type": "recorder/statistics_during_period",
            "statistic_ids": ["sensor.room_a_temperature"],
            "start_time": "2026-12-09T00:00:00+00:00",
            "end_time": "2026-12-10T00:00:00+00:00",
            "period": "day",
        }
    ]
    assert http.calls == []
    # A paged read gets a longer wait than that of the socket.
    assert ws.timeouts == [STATISTICS_TIMEOUT]
    # The default period is the default of the code harness.
    transport.call("ha.get_statistics", {"statistic_ids": ["sensor.x"], "start": "t"})
    assert ws.commands[-1]["period"] == "hour"
    assert "end_time" not in ws.commands[-1]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        # The channel refuses an ID outside the read scope (unauthorized on
        # the HA WebSocket): the code sees scope_denied, as in the code harness.
        (ChannelError("unauthorized", "outside the read scope"), "scope_denied"),
        # An app before TASK-241.3 does not know the command.
        (ChannelError("unknown_command", "Unknown command"), NO_EQUIVALENT),
        (ChannelError("home_assistant_error", "HA failed"), "home_assistant_error"),
    ],
)
def test_get_statistics_errors(error: ChannelError, code: str) -> None:
    ws = StatsSocket(error=error)
    reply = active(Transport(FakeHttp(), ha_socket=lambda: ws)).call(
        "ha.get_statistics", {"statistic_ids": ["sensor.x"], "start": "t"}
    )
    assert reply["ok"] is False
    assert reply["error"]["code"] == code


@pytest.mark.parametrize(
    "args",
    [
        # Review finding 2 of TASK-241.3: the argument rules of the code
        # harness give invalid_arguments, not call_failed.
        {"statistic_ids": [{"id": 1}]},
        {"statistic_ids": ["sensor.a", 1]},
        {"statistic_ids": ["sensor:energy"]},
        {"statistic_ids": []},
        {"statistic_ids": None},
        {"statistic_ids": "sensor.x"},
        {"statistic_ids": [f"sensor.s{i}" for i in range(51)]},
        {"statistic_ids": ["sensor.x"], "period": None},
        {"statistic_ids": ["sensor.x"], "period": ""},
        {"statistic_ids": ["sensor.x"], "period": "year"},
    ],
)
def test_get_statistics_refuses_bad_arguments(args: dict[str, Any]) -> None:
    ws = StatsSocket({})
    reply = active(Transport(FakeHttp(), ha_socket=lambda: ws)).call(
        "ha.get_statistics", {"start": "t", **args}
    )
    assert reply["ok"] is False
    assert reply["error"]["code"] == "invalid_arguments"
    assert ws.commands == []


def test_get_statistics_without_a_websocket() -> None:
    http = FakeHttp()
    reply = active(Transport(http, ha_socket=lambda: None)).call(
        "ha.get_statistics", {"statistic_ids": ["sensor.x"], "start": "t"}
    )
    assert reply["error"]["code"] == "ha_unavailable"
    assert http.calls == []


def test_removed_operator_tools() -> None:
    reply = active(Transport(FakeHttp())).call("operator.ask", {"question": "q"})
    assert reply["error"]["code"] == "tool_removed"


def test_call_service_live_on_the_websocket_marks_own_context() -> None:
    http = FakeHttp()
    socket = FakeSocket()
    transport = active(Transport(http, ha_socket=lambda: socket))
    reply = transport.call(
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.room_a"},
            "data": {"brightness": 10},
        },
    )
    assert reply == {"ok": True, "data": {"context_id": "ctx-1", "response": None}}
    assert socket.commands == [
        {
            "type": "call_service",
            "domain": "light",
            "service": "turn_on",
            "service_data": {"brightness": 10},
            "target": {"entity_id": "light.room_a"},
        }
    ]
    assert "ctx-1" in transport.own
    assert http.calls == []


def test_call_service_live_on_rest_merges_target_and_data() -> None:
    http = FakeHttp({"POST /ha/api/services/light/turn_on": []})
    transport = active(Transport(http))
    reply = transport.call(
        "ha.call_service",
        {"domain": "light", "service": "turn_on", "target": {"entity_id": "light.a"}},
    )
    assert reply["data"] == {"context_id": None, "response": None}
    assert http.calls[0][2] == {"entity_id": "light.a"}


def test_testing_switch_sends_no_service_call(tmp_path: Path) -> None:
    """AC #8: each service call becomes an output value; nothing goes to
    HA."""
    http = FakeHttp()
    socket = FakeSocket()
    record = tmp_path / "service_calls.jsonl"
    transport = active(
        Transport(
            http,
            Options(output_prefix="new_", testing=True, record_file=record),
            ha_socket=lambda: socket,
        )
    )
    for level in (10, 20):
        reply = transport.call(
            "ha.call_service",
            {
                "domain": "climate",
                "service": "set_temperature",
                "target": {"entity_id": ["climate.room_a"]},
                "data": {"temperature": level},
            },
        )
        assert reply["ok"] is True
        assert reply["data"]["response"] is None
    # Review M1: the call returns the context ID of the record write, and
    # the state change of the testing output is an own write.
    assert reply["data"]["context_id"] == "out-2"
    assert "out-1" in transport.own
    assert "out-2" in transport.own
    assert socket.commands == []
    assert not any("/ha/api/services" in p for p in http.paths("POST"))
    writes = [c for c in http.calls if c[1] == "/outputs/new_service_calls/value"]
    assert len(writes) == 2
    value = writes[1][2]
    assert value["value"] == "climate.set_temperature climate.room_a"
    assert json.loads(value["attributes"]["data"]) == {"temperature": 20}
    assert value["attributes"]["seq"] == 2
    lines = [json.loads(x) for x in record.read_text().splitlines()]
    assert [x["data"]["temperature"] for x in lines] == [10, 20]


def test_testing_switch_records_response_calls() -> None:
    """Review finding 1: a call with return_response is recorded too. A
    response-only service can change HA (for example a lock credential)."""
    http = FakeHttp()
    socket = FakeSocket()
    transport = active(Transport(http, Options(testing=True), ha_socket=lambda: socket))
    reply = transport.call(
        "ha.call_service",
        {
            "domain": "script",
            "service": "heat_up",
            "data": {"level": 3},
            "return_response": True,
        },
    )
    assert reply["ok"] is True
    assert reply["data"]["response"] is None
    assert socket.commands == []
    assert not any(p.startswith("/ha/api/services") for p in http.paths("POST"))
    assert http.paths("POST") == ["/outputs/service_calls/value"]
    assert transport.recorded[0]["return_response"] is True


def test_recorded_value_fits_the_output_limits() -> None:
    entry = {
        "domain": "notify",
        "service": "send",
        "target": {"entity_id": [f"light.l{i}" for i in range(100)]},
        "data": {"message": "x" * 20000},
        "invocation_id": "inv",
        "seq": 1,
        "at": "now",
    }
    state, attributes = recorded_value(entry)
    assert len(state) <= 255
    assert len(json.dumps(attributes, ensure_ascii=False).encode()) <= (
        MAX_ATTRIBUTE_BYTES
    )
    assert attributes["truncated"] is True


def test_output_set_uses_the_prefix() -> None:
    http = FakeHttp()
    transport = active(Transport(http, Options(output_prefix="new_")))
    reply = transport.call(
        "output.set",
        {"values": {"mode": "on", "level": 3}, "attributes": {"mode": {"why": "x"}}},
    )
    assert reply["data"]["changed"] == ["mode", "level"]
    # Review L1: one write for all keys, so one bad value stores nothing.
    assert http.calls == [
        (
            "POST",
            "/outputs/values",
            {
                "values": {"new_mode": "on", "new_level": 3},
                "attributes": {"new_mode": {"why": "x"}},
            },
            None,
        )
    ]


def test_output_set_maps_the_answer_to_the_keys_of_the_repository() -> None:
    http = FakeHttp(
        {
            "POST /outputs/values": {
                "changed": ["new_mode"],
                "confirmed": ["new_level"],
                "value_at": "2026-12-12T11:00:00+00:00",
                "context_id": "ctx-out",
            }
        }
    )
    transport = active(Transport(http, Options(output_prefix="new_")))
    reply = transport.call("output.set", {"values": {"mode": "on", "level": 3}})
    assert reply["data"] == {
        "changed": ["mode"],
        "confirmed": ["level"],
        "at": "2026-12-12T11:00:00+00:00",
    }


def test_output_set_refused_is_an_error_after_one_write() -> None:
    http = FakeHttp(
        {
            "POST /outputs/values": ChannelError(
                "bad_request", "level: not a number", 400
            )
        }
    )
    transport = active(Transport(http, Options()))
    reply = transport.call("output.set", {"values": {"mode": "on", "level": "x"}})
    assert reply["ok"] is False
    assert http.paths("POST") == ["/outputs/values"]


def test_an_output_write_is_own_only_for_its_repository() -> None:
    """Review M1: the context ID of an output write goes to the own writes
    of the repository that wrote it. A second repository in the same
    machine sees the change as external, as two agents do in the app."""
    http = FakeHttp()
    one = active(Transport(http, Options(output_prefix="a_")))
    two = active(Transport(http, Options(output_prefix="b_")))
    one.call("output.set", {"values": {"mode": "on"}})
    assert "out-1" in one.own
    assert "out-1" not in two.own
    # Both repositories watch the entity of the output of repository one.
    trigger = spec_module.Trigger(
        "mode", {"type": "event", "entity_ids": ["sensor.a_mode"]}
    )
    event = {
        "event_type": "state_changed",
        "data": {
            "entity_id": "sensor.a_mode",
            "new_state": {"context": {"id": "out-1"}},
        },
    }

    def run(transport: Transport) -> list[list[Change]]:
        delivered: list[list[Change]] = []
        events = EventTriggers(
            [trigger],
            60.0,
            lambda _t, changes: delivered.append(changes),
            lambda e: context_of(e) in transport.own,
        )
        events.feed(event)
        events.flush(trigger)
        events.stop()
        return delivered

    assert run(one) == []
    ((change,),) = run(two)
    assert change.own is False


def test_history_rows_have_the_websocket_form() -> None:
    answer = [
        [
            {
                "entity_id": "sensor.a",
                "state": "1",
                "last_changed": "2026-12-12T10:00:00+00:00",
                "last_updated": "2026-12-12T10:01:00+00:00",
            },
            {"state": "2", "last_changed": "2026-12-12T10:02:00+00:00"},
        ]
    ]
    rows = history_rows(answer)
    first = datetime(2026, 12, 12, 10, 0, tzinfo=UTC).timestamp()
    assert rows == {
        "sensor.a": [
            {"s": "1", "lu": first + 60, "lc": first},
            {"s": "2", "lu": first + 120},
        ]
    }


def test_get_history_asks_for_minimal_rows() -> None:
    http = FakeHttp({"GET /ha/api/history/period/2026-12-12T00%3A00%3A00": []})
    transport = active(Transport(http))
    reply = transport.call(
        "ha.get_history",
        {"entity_ids": ["sensor.b", "sensor.a"], "start": "2026-12-12T00:00:00"},
    )
    assert reply == {"ok": True, "data": {}}
    query = http.calls[0][3]
    assert query["filter_entity_id"] == "sensor.a,sensor.b"
    assert query["significant_changes_only"] == "0"


def test_pins() -> None:
    """The pin ID comes from GET /pins: DELETE /pins/<id> takes it, not the
    message ID."""
    pin = {"id": "a" * 32, "message_id": "post-1", "title": "Valve?"}
    http = FakeHttp(
        {
            "POST /messages": {"id": "post-1"},
            "GET /pins": {"pins": [pin]},
            f"DELETE /pins/{'a' * 32}": {},
        }
    )
    transport = active(Transport(http))
    pinned = transport.call("self.pin", {"title": "Valve?", "text": "Which valve?"})
    assert pinned["data"]["pin_id"] == "a" * 32
    assert pinned["data"]["message_id"] == "post-1"
    assert http.calls[0][2] == {"text": "Which valve?", "pin": True, "title": "Valve?"}
    assert transport.call("self.list_pins", {})["data"] == {"pins": [pin]}
    assert transport.call("self.unpin", {"pin_id": "a" * 32})["ok"] is True


# ------------------------------------------------------------ cron


def test_cron_next_after() -> None:
    zone = ZoneInfo("Europe/London")
    after = datetime(2026, 12, 12, 10, 7, tzinfo=UTC)
    assert Cron.parse("*/5 * * * *").next_after(after, zone) == datetime(
        2026, 12, 12, 10, 10, tzinfo=zone
    )
    # 2026-12-12 is a Saturday. Day 0 and 7 are Sunday.
    assert Cron.parse("0 4 * * 0").next_after(after, zone).day == 13
    assert Cron.parse("0 4 * * 7").next_after(after, zone).day == 13
    # Both day fields set: both must match (the APScheduler rule of the app).
    fire = Cron.parse("0 0 13 * mon").next_after(after, zone)
    assert (fire.day, fire.weekday()) == (13, 0)
    assert Cron.parse("0 9 * jan mon-fri").next_after(after, zone).month == 1
    with pytest.raises(CronError):
        Cron.parse("61 * * * *")


def test_every_seconds_and_at() -> None:
    start = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    every = spec_module.Trigger("t", {"type": "time", "every_seconds": 300})
    assert next_due(every, start, UTC, start) == start + timedelta(seconds=300)
    later = start + timedelta(seconds=301)
    assert next_due(every, later, UTC, start) == start + timedelta(seconds=600)
    once = spec_module.Trigger("o", {"type": "time", "at": "2026-12-12T09:00:00+00:00"})
    assert next_due(once, start, UTC, start) is None


# ------------------------------------------------------------ agent.toml


def test_spec_reads_triggers_and_old_names() -> None:
    raw = {
        "invocation": "typed",
        "triggers": [
            {"id": "tick", "type": "time", "every_seconds": 60},
            {
                "id": "talk",
                "type": "time",
                "cron": "0 4 * * *",
                "deliver": "conversation",
            },
            {"id": "off", "type": "time", "every_seconds": 60, "enabled": False},
        ],
        "subscriptions": [
            {"id": "door", "kind": "state", "entities": ["binary_sensor.door"]}
        ],
        "outputs": {"mode": {"platform": "sensor", "required": False}},
        "inputs": {"boost": {"platform": "button"}},
    }
    spec = spec_module.parse(raw)
    assert spec.typed is True
    assert [t.id for t in spec.triggers] == ["tick", "talk", "door"]
    door = spec.triggers[2].spec
    assert door["entity_ids"] == ["binary_sensor.door"]
    assert door["include_own_writes"] is False
    assert spec.outputs == {"mode": {"platform": "sensor"}}
    assert any("conversation" in n for n in spec.notes)
    assert any("[inputs]" in n for n in spec.notes)


@pytest.mark.parametrize(
    "trigger",
    [
        {"id": "a", "type": "time"},
        {"id": "a", "type": "time", "cron": "* * *"},
        {"id": "a", "type": "event"},
        {"id": "a", "type": "time", "at": "2026-12-12T10:00:00"},
        {"type": "time", "every_seconds": 1},
    ],
)
def test_spec_refuses_bad_triggers(trigger: dict[str, Any]) -> None:
    with pytest.raises(spec_module.SpecError):
        spec_module.parse({"triggers": [trigger]})


# ------------------------------------------------------------ payloads


def test_schedule_payload_has_the_app_form() -> None:
    trigger = spec_module.Trigger(
        "tick",
        {
            "type": "time",
            "every_seconds": 60,
            "deliver": "code",
            "note": "control step",
            "instructions": "Step.",
            "data": {"purpose": "x"},
        },
    )
    due = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    data, caller = schedule_payload(trigger, "a/tick", due, 2)
    assert data["schedule"] == {
        "id": "tick",
        "type": "interval",
        "due_at": due.isoformat(),
        "missed_count": 2,
        "item_id": "a/tick",
        "every_seconds": 60,
        "note": "control step",
    }
    assert data["trigger"]["id"] == "tick"
    assert data["trigger"]["instructions"] == "Step."
    assert data["data"] == {"purpose": "x"}
    assert caller == {"schedule_id": "a/tick", "trigger_id": "a/tick"}


def test_event_triggers_debounce_and_own_writes() -> None:
    trigger = spec_module.Trigger(
        "door",
        {
            "type": "event",
            "entity_ids": ["binary_sensor.door"],
            "include_own_writes": False,
        },
    )
    delivered: list[list[Change]] = []
    done = threading.Event()

    def deliver(_trigger: spec_module.Trigger, changes: list[Change]) -> None:
        delivered.append(changes)
        done.set()

    events = EventTriggers(
        [trigger], 0.05, deliver, lambda e: e.get("context", {}).get("id") == "mine"
    )
    base = {"event_type": "state_changed", "time_fired": "t"}
    state = {"entity_id": "binary_sensor.door", "new_state": {"state": "on"}}
    events.feed({**base, "data": state})
    events.feed({**base, "data": state, "context": {"id": "mine"}})
    events.feed({**base, "data": {"entity_id": "binary_sensor.other"}})
    events.feed({**base, "data": state})
    assert done.wait(2)
    assert len(delivered) == 1
    assert len(delivered[0]) == 2
    data, _ = event_payload(trigger, "a/door", delivered[0], 5.0)
    assert data["count"] == 2
    assert data["subscription"]["id"] == "door"
    assert data["changes"][0]["origin"] == "external"
    assert data["changes"][0]["new_state"]["state"] == "on"


def _door(include_own_writes: bool = False) -> spec_module.Trigger:
    return spec_module.Trigger(
        "door",
        {
            "type": "event",
            "entity_ids": ["binary_sensor.door"],
            "include_own_writes": include_own_writes,
        },
    )


def _door_event(context_id: str) -> dict[str, Any]:
    return {
        "event_type": "state_changed",
        "time_fired": "t",
        "data": {
            "entity_id": "binary_sensor.door",
            "new_state": {"state": "on", "context": {"id": context_id}},
        },
    }


def test_debounce_zero_delivers_inside_feed() -> None:
    """With no call in flight, debounce 0 delivers in ``feed`` itself: no
    timer, so no timer delay (TASK-241.8)."""
    delivered: list[list[Change]] = []
    own = OwnContexts()
    events = EventTriggers(
        [_door()],
        0.0,
        lambda _t, changes: delivered.append(changes),
        lambda e: context_of(e) in own,
        busy=own.busy,
    )
    started = time.perf_counter()
    events.feed(_door_event("external-1"))
    elapsed = time.perf_counter() - started
    assert len(delivered) == 1
    assert delivered[0][0].own is False
    assert events._timers == {}
    assert events._held == {}
    assert elapsed < 1.0  # loose: the proof is delivery before feed returns
    events.feed(_door_event("external-2"))
    assert len(delivered) == 2


def test_change_before_the_answer_is_own_with_debounce_zero() -> None:
    """HA sends the state change of a call before the answer. The trigger
    holds the change while the call is in flight, and decides own when the
    answer has the context ID."""
    own = OwnContexts()
    dropped: list[list[Change]] = []
    kept: list[list[Change]] = []
    plain, with_own = _door(), spec_module.Trigger("door_all", _door(True).spec)
    events = EventTriggers(
        [plain, with_own],
        0.0,
        lambda t, changes: (dropped if t.id == "door" else kept).append(changes),
        lambda e: context_of(e) in own,
        busy=own.busy,
    )
    own.on_idle.append(events.release)

    @dataclass
    class EchoSocket:
        """Feeds the state change of the call, and an external change, before
        the answer, as the reader thread of HA does."""

        def command(self, message: dict[str, Any], timeout: float | None = None) -> Any:
            events.feed(_door_event("ctx-own"))
            events.feed(_door_event("ctx-other"))
            assert dropped == [] and kept == []
            return {"context": {"id": "ctx-own"}, "response": None}

    transport = active(Transport(FakeHttp(), ha_socket=EchoSocket, own=own))
    reply = transport.call(
        "ha.call_service",
        {"domain": "light", "service": "turn_on", "target": {"entity_id": "light.a"}},
    )
    assert reply["ok"] is True
    assert own.in_flight == 0
    # Without include_own_writes the own change goes; the external one stays.
    assert [
        [c.event["data"]["new_state"]["context"]["id"] for c in d] for d in dropped
    ] == [["ctx-other"]]
    assert [[(c.own) for c in d] for d in kept] == [[True, False]]
    assert events._held == {}


def test_output_write_in_flight_holds_the_change() -> None:
    own = OwnContexts()
    delivered: list[list[Change]] = []
    events = EventTriggers(
        [_door()],
        0.0,
        lambda _t, changes: delivered.append(changes),
        lambda e: context_of(e) in own,
        busy=own.busy,
    )
    own.on_idle.append(events.release)

    class EchoHttp(FakeHttp):
        def request(
            self, method: str, path: str, body: Any = None, *a: Any, **k: Any
        ) -> Any:
            events.feed(_door_event("ctx-write"))
            return {"changed": [], "confirmed": [], "context_id": "ctx-write"}

    transport = Transport(EchoHttp(), own=own)
    transport.set_outputs({"mode": "on"})
    assert delivered == []
    assert events._held == {}


def test_hold_ends_after_the_bounded_wait() -> None:
    """A call that never answers holds the changes for ``own_wait`` seconds
    at most. Then the trigger decides with what it knows."""
    delivered: list[list[Change]] = []
    done = threading.Event()

    def deliver(_t: spec_module.Trigger, changes: list[Change]) -> None:
        delivered.append(changes)
        done.set()

    events = EventTriggers([_door()], 0.0, deliver, busy=lambda: True, own_wait=0.05)
    events.feed(_door_event("a"))
    events.feed(_door_event("b"))
    assert delivered == []
    assert done.wait(2)
    assert [c.own for c in delivered[0]] == [False, False]
    assert events._held == {}


def test_debounce_waits_for_the_call_at_its_end() -> None:
    """A debounce above 0 still holds at its end while a call is in flight,
    and release delivers."""
    own = OwnContexts()
    delivered: list[list[Change]] = []
    events = EventTriggers(
        [_door()],
        0.01,
        lambda _t, changes: delivered.append(changes),
        lambda e: context_of(e) in own,
        busy=own.busy,
    )
    own.on_idle.append(events.release)
    with own.writing():
        events.feed(_door_event("ctx-1"))
        events.feed(_door_event("ctx-x"))
        deadline = time.monotonic() + 2
        while "door" not in events._held and time.monotonic() < deadline:
            time.sleep(0.005)
        assert "door" in events._held
        assert delivered == []
        own.add("ctx-1")
    assert [[context_of(c.event) for c in d] for d in delivered] == [["ctx-x"]]
    events.stop()


def test_failed_call_leaves_nothing_in_flight() -> None:
    own = OwnContexts()
    idle: list[int] = []
    own.on_idle.append(lambda: idle.append(own.in_flight))

    class Broken:
        def command(self, message: dict[str, Any], timeout: float | None = None) -> Any:
            raise ChannelError("ha_unavailable", "down")

    transport = active(Transport(FakeHttp(), ha_socket=Broken, own=own))
    transport.call("ha.call_service", {"domain": "light", "service": "turn_on"})
    assert own.in_flight == 0
    assert own.busy() is False
    assert idle == [0]


# ------------------------------------------------------------ config


def test_config_refuses_two_inbox_readers(tmp_path: Path) -> None:
    raw = {
        "repo": [
            {"name": "a", "path": str(tmp_path), "python": "py", "inbox": True},
            {"name": "b", "path": str(tmp_path), "python": "py", "inbox": True},
        ]
    }
    with pytest.raises(config_module.ConfigError, match="inbox"):
        config_module.parse(raw)


def test_plan_refuses_output_clash(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "agent.toml").write_text(
            '[outputs.mode]\nplatform = "sensor"\n'
        )
    raw = {
        "repo": [
            {"name": "a", "path": str(tmp_path / "a"), "python": "py"},
            {"name": "b", "path": str(tmp_path / "b"), "python": "py"},
        ]
    }
    with pytest.raises(config_module.ConfigError, match="output_prefix"):
        plan(config_module.parse(raw))
    raw["repo"][1]["output_prefix"] = "b_"
    found = plan(config_module.parse(raw))
    assert found[1]["outputs"] == ["b_mode"]


# ------------------------------------------------------------ child


def _repo(tmp_path: Path, name: str, module: str, toml: str, code: str) -> Path:
    root = tmp_path / name
    (root / "src").mkdir(parents=True)
    (root / "state").mkdir()
    (root / "agent.toml").write_text(toml)
    (root / "src" / f"{module}.py").write_text(code)
    (root / ".git" / "refs" / "heads").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (root / ".git" / "refs" / "heads" / "main").write_text("ab" * 20 + "\n")
    return root


def test_child_runs_handle_with_the_invocation_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child of one repository with a plain (dict) entry function. A
    stub ``hagent`` stands in for the client library of Python 3.14."""
    monkeypatch.chdir(tmp_path)
    stub = tmp_path / "client" / "hagent"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text("")
    code = (
        "import json, pathlib, sys\n"
        "def handle(invocation):\n"
        "    pathlib.Path('state/last.json').write_text(json.dumps(invocation))\n"
        "    call = sys.modules['_hagent_channel'].call\n"
        "    call('ha.call_service', {'domain': 'switch', 'service': 'turn_on',\n"
        "         'target': {'entity_id': 'switch.pump'}})\n"
        "    return {'outputs': {'mode': 'heat'}, 'attention': 'look'}\n"
    )
    toml = (
        'entry = "runner_one:handle"\n'
        '[[triggers]]\nid = "tick"\ntype = "time"\nevery_seconds = 60\n'
        '[outputs.mode]\nplatform = "sensor"\n'
    )
    root = _repo(tmp_path, "one", "runner_one", toml, code)
    raw = {
        "runner": {"client": str(stub.parent), "state": str(tmp_path / "var")},
        "repo": [
            {
                "name": "one",
                "path": str(root),
                "python": "py",
                "output_prefix": "new_",
                "testing": True,
            }
        ],
    }
    config = config_module.parse(raw)
    http = FakeHttp(
        {
            "GET /self": {"agent_id": "a" * 32},
            "GET /self/scope": {"level": "read"},
            "GET /ha/api/config": {"time_zone": "Europe/London"},
            "POST /messages": {"id": "post-1"},
        }
    )
    child = Child(config, config.repo("one"), http)
    child.prepare()
    assert "PUT /outputs/new_mode" in [f"{m} {p}" for m, p, _, _ in http.calls]
    assert "PUT /outputs/new_service_calls" in [f"{m} {p}" for m, p, _, _ in http.calls]
    outcome = child.once("tick")
    assert outcome.error is None
    sent = json.loads((root / "state" / "last.json").read_text())
    assert sent["kind"] == "schedule"
    assert sent["agent_id"] == "a" * 32
    assert sent["mode"] == "live"
    assert sent["commit"] == {"sha": "ab" * 20, "dirty": False}
    assert sent["data"]["schedule"]["id"] == "tick"
    assert sent["caller"]["trigger_id"] == "one/tick"
    posts = http.paths("POST")
    assert "/outputs/values" in posts
    assert "/outputs/new_service_calls/value" in posts
    assert not any(p.startswith("/ha/api/services") for p in posts)
    assert "/messages" in posts


def test_child_maps_inbox_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    stub = tmp_path / "client" / "hagent"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text("")
    code = (
        "def handle(invocation):\n"
        "    return {'response': {'kind': invocation['kind'],\n"
        "            'text': invocation['text'],\n"
        "            'data_text': invocation['data'].get('text')}}\n"
    )
    root = _repo(tmp_path, "two", "runner_two", 'entry = "runner_two:handle"\n', code)
    raw = {
        "runner": {"client": str(stub.parent), "state": str(tmp_path / "var")},
        "repo": [{"name": "two", "path": str(root), "python": "py", "inbox": True}],
    }
    config = config_module.parse(raw)
    http = FakeHttp(
        {
            "GET /self": {"agent_id": "b" * 32},
            "GET /ha/api/config": {"time_zone": "UTC"},
            "POST /inbox/inbox-1/result": {},
            "POST /inbox/ack": {},
            "POST /messages": {"id": "post-1"},
        }
    )
    child = Child(config, config.repo("two"), http)
    child.prepare()
    child.take_item(
        {
            "id": "inbox-1",
            "kind": "invocation",
            "invocation_id": "c" * 32,
            "data": {"source": "invoke", "text": "Is it warm?", "data": {}},
        }
    )
    child.take_item({"id": "inbox-2", "kind": "message", "data": {"text": "hi"}})
    job = child._take(0)
    assert isinstance(job, Job)
    assert child.run_job(job).error is None
    result = [c for c in http.calls if c[1] == "/inbox/inbox-1/result"]
    assert result[0][2] == {
        "result": {"kind": "call", "text": "Is it warm?", "data_text": "Is it warm?"}
    }
    acks = [c[2] for c in http.calls if c[1] == "/inbox/ack"]
    assert acks == [{"ids": ["inbox-2"]}]


def test_plain_result() -> None:
    assert plain_result(None) == {"outputs": {}}
    with pytest.raises(TypeError):
        plain_result(3)
    with pytest.raises(TypeError):
        plain_result({"other": 1})


def test_read_commit_from_packed_refs(tmp_path: Path) -> None:
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "packed-refs").write_text("# pack\n" + "cd" * 20 + " refs/heads/main\n")
    assert read_commit(tmp_path) == "cd" * 20


# ------------------------------------------------------------ WebSocket


def _serve_ws(path: str, seen: list[Any]) -> threading.Thread:
    """A fake HA WebSocket of the channel on a UNIX socket: one client."""
    import socket as socket_module  # noqa: PLC0415

    from hagent_runner.ws import _Reader, encode_frame  # noqa: PLC0415

    server = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
    server.bind(path)
    server.listen(1)

    def run() -> None:
        conn, _ = server.accept()
        head = b""
        while b"\r\n\r\n" not in head:
            head += conn.recv(4096)
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n")
        reader = _Reader(conn)

        def send(message: Any) -> None:
            conn.sendall(encode_frame(0x1, json.dumps(message).encode()))

        def recv() -> Any:
            _fin, _op, payload = reader.frame()
            return json.loads(payload)

        send({"type": "auth_required"})
        seen.append(recv())
        send({"type": "auth_ok"})
        sub = recv()
        seen.append(sub)
        send({"id": sub["id"], "type": "result", "success": True, "result": None})
        call = recv()
        seen.append(call)
        # A coalesced frame: the event, then the result.
        event = {"event_type": "state_changed", "data": {"entity_id": "light.a"}}
        send(
            [
                {"id": sub["id"], "type": "event", "event": event},
                {
                    "id": call["id"],
                    "type": "result",
                    "success": True,
                    "result": {"context": {"id": "ctx-9"}, "response": None},
                },
            ]
        )
        refused = recv()
        send(
            {
                "id": refused["id"],
                "type": "result",
                "success": False,
                "error": {"code": "unauthorized", "message": "scope"},
            }
        )
        # The channel ends the subscription; the connection stays open.
        send(
            {
                "id": sub["id"],
                "type": "result",
                "success": False,
                "error": {"code": "home_assistant_error", "message": "HA restart"},
            }
        )
        conn.recv(10)
        conn.close()
        server.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_ha_socket_round_trip() -> None:
    """Commands, events, a refused command, and the end of a subscription
    by the channel: the socket closes, so the child subscribes again."""
    from hagent_runner.ws import HaSocket  # noqa: PLC0415

    # A UNIX socket path has at most 107 bytes: the pytest folders are long.
    with tempfile.TemporaryDirectory(prefix="hr-", dir="/tmp") as folder:
        _round_trip(HaSocket, str(Path(folder) / "ha.sock"))


def _round_trip(socket_class: Any, path: str) -> None:
    HaSocket = socket_class  # noqa: N806
    seen: list[Any] = []
    thread = _serve_ws(path, seen)
    events: list[tuple[int, dict[str, Any]]] = []
    ws = HaSocket(lambda i, e: events.append((i, e)), path=path, timeout=5)
    sub = ws.subscribe({"type": "subscribe_events", "event_type": "state_changed"})
    result = ws.command({"type": "call_service", "domain": "light", "service": "x"})
    assert result == {"context": {"id": "ctx-9"}, "response": None}
    assert events == [
        (sub, {"event_type": "state_changed", "data": {"entity_id": "light.a"}})
    ]
    with pytest.raises(ChannelError) as refused:
        ws.command({"type": "call_service", "domain": "lock", "service": "unlock"})
    assert refused.value.code == "unauthorized"
    for _ in range(100):
        if ws.closed:
            break
        time.sleep(0.02)
    assert ws.closed
    thread.join(5)
    assert seen[0] == {"type": "auth", "access_token": "hagent"}
    assert seen[1]["type"] == "subscribe_events"


def test_own_write_is_decided_at_flush() -> None:
    """HA sends the state change before the result of the call: the context
    ID of the call is known only after ``feed``."""
    trigger = spec_module.Trigger(
        "valve",
        {"type": "event", "entity_ids": ["climate.a"], "include_own_writes": False},
    )
    own: set[str] = set()
    delivered: list[list[Change]] = []
    events = EventTriggers(
        [trigger],
        60.0,
        lambda _t, c: delivered.append(c),
        lambda e: e["data"]["new_state"]["context"]["id"] in own,
    )
    event = {
        "event_type": "state_changed",
        "data": {"entity_id": "climate.a", "new_state": {"context": {"id": "c1"}}},
    }
    events.feed(event)
    own.add("c1")
    events.flush(trigger)
    events.stop()
    assert delivered == []


def test_testing_record_failure_does_not_reach_the_code() -> None:
    http = FakeHttp(
        {
            "POST /outputs/service_calls/value": ChannelError(
                "rate_limited", "120 changes in 60 s", 429
            )
        }
    )
    transport = active(Transport(http, Options(testing=True)))
    reply = transport.call(
        "ha.call_service",
        {"domain": "switch", "service": "turn_on", "target": {"entity_id": "switch.a"}},
    )
    assert reply["ok"] is True
    assert transport.recorded[0]["service"] == "turn_on"
    # No write passed: a random context ID that no state change carries.
    assert len(reply["data"]["context_id"]) == 32
    assert reply["data"]["context_id"] not in transport.own


def test_cron_weekday_step_ends_on_saturday() -> None:
    assert Cron.parse("0 0 * * 1/2").weekdays == frozenset({1, 3, 5})
    assert Cron.parse("0 0 * * */2").weekdays == frozenset({0, 2, 4, 6})


def test_default_agent_dropin(tmp_path: Path) -> None:
    from hagent_runner.supervisor import DROPIN_TEXT, default_agent  # noqa: PLC0415

    dropin = tmp_path / "hagent-agent.service.d" / "50-hagent-runner.conf"
    runs: list[list[str]] = []
    default_agent(True, dropin, runs.append)
    assert dropin.read_text() == DROPIN_TEXT
    assert runs == [["daemon-reload"], ["stop", "hagent-agent.service"]]
    runs.clear()
    default_agent(False, dropin, runs.append)
    assert not dropin.exists()
    assert runs == [["daemon-reload"], ["start", "hagent-agent.service"]]
    runs.clear()
    default_agent(False, dropin, runs.append)
    assert runs == []


def test_testing_repository_needs_level_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    stub = tmp_path / "client" / "hagent"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text("")
    root = _repo(
        tmp_path,
        "lvl",
        "runner_lvl",
        'entry = "runner_lvl:handle"\n',
        "def handle(i):\n    return None\n",
    )
    raw = {
        "runner": {"client": str(stub.parent), "state": str(tmp_path / "var")},
        "repo": [{"name": "lvl", "path": str(root), "python": "py", "testing": True}],
    }
    config = config_module.parse(raw)
    http = FakeHttp(
        {
            "GET /self": {"agent_id": "a" * 32},
            "GET /self/scope": {"level": "control"},
            "GET /ha/api/config": {"time_zone": "UTC"},
        }
    )
    child = Child(config, config.repo("lvl"), http)
    with pytest.raises(StartError, match="level"):
        child.prepare()
    child._loop.close()


def test_debounce_zero_is_accepted_with_event_triggers(tmp_path: Path) -> None:
    (tmp_path / "agent.toml").write_text(
        '[[triggers]]\nid = "door"\ntype = "event"\nentities = ["binary_sensor.door"]\n'
        "debounce_seconds = 0\n"
    )
    raw = {
        "repo": [
            {"name": "a", "path": str(tmp_path), "python": "py", "debounce_seconds": 0}
        ]
    }
    found = plan(config_module.parse(raw))
    assert found[0]["repo"] == "a"


def test_old_names_get_the_event_id_of_the_app() -> None:
    spec = spec_module.parse(
        {
            "schedules": [{"id": "x", "every_seconds": 60}],
            "subscriptions": [
                {"id": "x", "entities": ["sensor.a"]},
                {"id": "y", "entities": ["sensor.b"]},
            ],
            "triggers": [{"id": "x_event", "type": "time", "every_seconds": 30}],
        }
    )
    assert [t.id for t in spec.triggers] == ["x_event", "x", "x_event_2", "y"]


@dataclass
class _FlakySocket:
    """A HA WebSocket whose first subscribe fails."""

    fails: list[bool]
    closed: bool = False
    subscribed: int = 0

    def subscribe(self, message: dict[str, Any]) -> int:
        if self.fails.pop(0):
            raise ChannelError("ha_unavailable", "HA is not ready")
        self.subscribed += 1
        return 1

    def command(self, message: dict[str, Any], timeout: float | None = None) -> Any:
        return {"context": {"id": "c"}}

    def close(self) -> None:
        self.closed = True


def test_failed_subscribe_closes_and_subscribes_again(tmp_path: Path) -> None:
    """Review finding 2: a failed subscribe closes the socket, and the next
    connect subscribes again."""
    raw = {"repo": [{"name": "a", "path": str(tmp_path), "python": "py"}]}
    config = config_module.parse(raw)
    fails = [True, False]
    sockets: list[_FlakySocket] = []

    def connect(_on_event: Any) -> _FlakySocket:
        sockets.append(_FlakySocket(fails))
        return sockets[-1]

    child = Child(config, config.repo("a"), FakeHttp(), connect_ws=connect)
    trigger = spec_module.Trigger(
        "door", {"type": "event", "entity_ids": ["binary_sensor.door"]}
    )
    child._events = EventTriggers([trigger], 5.0, lambda _t, _c: None)
    assert child._socket() is None
    assert sockets[0].closed is True
    second = child._socket()
    assert second is sockets[1]
    assert second.subscribed == 1
    assert child._socket() is second
    child._loop.close()


def test_pins_are_kept_apart_by_repository() -> None:
    """Review finding 10: two repositories of one machine share its pins."""
    http = FakeHttp(
        {
            "POST /messages": {"id": "post-1"},
            "GET /pins": {
                "pins": [
                    {"id": "p1", "message_id": "post-1", "title": "[a] Valve?"},
                    {"id": "p2", "message_id": "post-2", "title": "[b] Door?"},
                ]
            },
            "DELETE /pins/p1": {},
        }
    )
    transport = active(Transport(http, Options(label="a")))
    pinned = transport.call("self.pin", {"title": "Valve?", "text": "Which?"})
    assert pinned["data"] == {
        "pin_id": "p1",
        "message_id": "post-1",
        "title": "[a] Valve?",
    }
    assert http.calls[0][2]["title"] == "[a] Valve?"
    listed = transport.call("self.list_pins", {})["data"]["pins"]
    assert [p["id"] for p in listed] == ["p1"]
    refused = transport.call("self.unpin", {"pin_id": "p2"})
    assert refused["error"]["code"] == "not_found"
    assert "DELETE" not in [m for m, *_ in http.calls]
    assert transport.call("self.unpin", {"pin_id": "p1"})["ok"] is True
    assert transport.mark("look") == "[a] look"


def test_child_skips_a_plain_hagent_folder_in_the_start_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service starts in ``/``, which holds the metadata folder
    ``/hagent``. ``python -m`` puts the start folder on the path. The child
    must not take that plain folder (a namespace package) for the client
    library."""
    start = tmp_path / "start"
    (start / "hagent").mkdir(parents=True)
    monkeypatch.chdir(start)
    others = [p for p in sys.path if not p.endswith("/client")]
    monkeypatch.setattr(sys, "path", [str(start), *others])
    monkeypatch.delitem(sys.modules, "hagent", raising=False)
    stub = tmp_path / "client" / "hagent"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text("REAL = True\n")
    code = "def handle(invocation):\n    return {}\n"
    toml = 'entry = "runner_ns:handle"\n'
    root = _repo(tmp_path, "ns", "runner_ns", toml, code)
    raw = {
        "runner": {"client": str(stub.parent), "state": str(tmp_path / "var")},
        "repo": [{"name": "ns", "path": str(root), "python": "py"}],
    }
    config = config_module.parse(raw)
    http = FakeHttp(
        {
            "GET /self": {"agent_id": "a" * 32},
            "GET /ha/api/config": {"time_zone": "UTC"},
        }
    )
    Child(config, config.repo("ns"), http).prepare()
    assert getattr(sys.modules["hagent"], "REAL", False) is True
    assert str(start) not in sys.path


# ------------------------------------------------- git repositories (TASK-241.7)


def _git_tree(root: Path) -> Path:
    """A git repository with two runner folders, as the Climate machine."""
    top = root / "srv" / "climate-agent"
    (top / ".git").mkdir(parents=True)
    for name in ("fusion", "heating"):
        (top / name).mkdir()
    return top


def test_one_git_repository_is_registered_once(tmp_path: Path) -> None:
    top = _git_tree(tmp_path)
    link = tmp_path / "repo"
    link.symlink_to(top / "fusion")
    found, notes = gitrepos.discover([link, top / "heating", top / "fusion"])
    assert found == [gitrepos.GitRepo("climate-agent", top)]
    assert notes == []


def test_a_git_file_and_a_bad_name_are_skipped(tmp_path: Path) -> None:
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: /elsewhere\n")
    odd = tmp_path / "Odd Name"
    (odd / ".git").mkdir(parents=True)
    plain = tmp_path / "plain"
    plain.mkdir()
    found, notes = gitrepos.discover([linked, odd, plain])
    assert found == []
    assert len(notes) == 3
    assert "file or a link" in notes[0]
    assert "[[git]]" in notes[1]
    assert "no git repository" in notes[2]


def test_git_tables_replace_the_discovery(tmp_path: Path) -> None:
    from hagent_runner.supervisor import Supervisor  # noqa: PLC0415

    top = _git_tree(tmp_path)
    raw = {
        "repo": [{"name": "fusion", "path": str(top / "fusion"), "python": "py"}],
        "git": [{"name": "climate", "path": "/srv/climate-agent"}],
    }
    config = config_module.parse(raw)
    assert Supervisor(config, tmp_path / "runner.toml").git_repos() == [
        gitrepos.GitRepo("climate", Path("/srv/climate-agent"))
    ]
    discovered = config_module.parse({"repo": raw["repo"]})
    assert Supervisor(discovered, tmp_path / "runner.toml").git_repos() == [
        gitrepos.GitRepo("climate-agent", top)
    ]


@pytest.mark.parametrize(
    "git",
    [
        [{"name": "Bad", "path": "/srv/x"}],
        [{"name": "x", "path": "srv/x"}],
        [{"name": "x", "path": "/srv/x", "remote": "https://github.com/a/b"}],
        [{"name": "x", "path": "/a"}, {"name": "x", "path": "/b"}],
    ],
)
def test_bad_git_tables_are_refused(tmp_path: Path, git: list[Any]) -> None:
    raw = {"repo": [{"name": "a", "path": str(tmp_path), "python": "py"}], "git": git}
    with pytest.raises(config_module.ConfigError):
        config_module.parse(raw)


def test_the_registration_waits_for_the_channel() -> None:
    http = FakeHttp()
    answers: list[Any] = [
        ChannelError("no_channel", "the channel failed"),
        {"name": "climate-agent"},
    ]

    def put(method: str, path: str, body: Any = None, **_: Any) -> Any:
        http.calls.append((method, path, body, None))
        answer = answers.pop(0)
        if isinstance(answer, ChannelError):
            raise answer
        return answer

    http.request = put  # type: ignore[method-assign, assignment]
    repos = [gitrepos.GitRepo("climate-agent", Path("/srv/climate-agent"))]
    done = gitrepos.register(http, repos, threading.Event(), first_wait=0.01)
    assert done == ["climate-agent"]
    assert http.calls[-1] == (
        "PUT",
        "/self/repos/climate-agent",
        {"path": "/srv/climate-agent"},
        None,
    )
    assert len(http.calls) == 2


def test_a_refused_registration_is_not_tried_again() -> None:
    http = FakeHttp()
    http.routes["PUT /self/repos/x"] = ChannelError("bad_request", "no .git", 400)
    http.routes["PUT /self/repos/y"] = {"name": "y"}
    repos = [gitrepos.GitRepo("x", Path("/x")), gitrepos.GitRepo("y", Path("/y"))]
    assert gitrepos.register(http, repos, threading.Event()) == ["y"]
    assert http.paths("PUT") == ["/self/repos/x", "/self/repos/y"]
