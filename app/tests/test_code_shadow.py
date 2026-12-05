"""Tests of shadow mode for code agents (TASK-66.7, design-code-first 16).

The tests prove the acceptance criteria:

- AC1: with ``code_agents`` off, or for a pipeline agent, nothing changes.
  A pipeline agent cannot have the mode ``shadow``.
- AC2: in shadow mode no HA service call, output value or peer message
  leaves the app. One case for each write tool of the code tool set; a new
  write tool without a case fails ``test_each_write_code_tool_has_a_case``.
- AC3: each would-be write and each shadow output value has a row with the
  time, the invocation ID and the arguments, and the API lists the rows.
- AC4: the scope check and the approval refusal still apply in shadow mode.
  A call that can wait for the approver waits as in live mode (TASK-147).
- AC5: a shadow agent has no output entity in HA (``test_link.py``) and the
  outputs of its results are not set.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.code.api import CodeApi
from hagent_app.code.calls import CodeCalls
from hagent_app.code.contract import invocation_data
from hagent_app.outputs.spec import OutputSpec
from hagent_app.repos.render import core_block
from hagent_app.tools.base import Prepared, ShadowEntry, ToolContext
from hagent_app.tools.executor import ALL_TOOLS, CODE_TOOL_NAMES, ToolExecutor
from hagent_app.tools.shadow import (
    MAX_ARGUMENT_CHARS,
    ShadowLog,
    ShadowQuery,
)
from helpers.agents import definition
from helpers.code import Rig, make_rig
from helpers.legacy import with_legacy_private_store
from helpers.tools import Harness, harness
from pydantic import ValidationError
from test_code_calls import CODE_CASES, TURN_ON
from test_tool_executor import (
    DECIDE_ACTION,
    DECIDER,
    FORECAST,
    READ_LOUNGE_LIGHT,
    READ_WEATHER,
    Case,
    _add_services,
    _agent_for,
    _resolve_args,
    _ro_call,
    one_per_code,
)

INVOCATION = "inv-shadow"
CONTROL_KITCHEN = {"level": "control", "scope": {"areas": ["kitchen"]}}
ROOM_OUTPUT = {"key": "room", "name": "Room", "platform": "sensor"}
TEMP_OUTPUT = {
    "key": "temp",
    "name": "Temperature",
    "platform": "sensor",
    "unit": "°C",
    "state_class": "measurement",
}
OLD_BOOLEAN = {"id": "guest", "name": "Guest mode", "icon": None}
ADMIN_UPDATE = {
    "command": {
        "type": "input_boolean/update",
        "input_boolean_id": "guest",
        "name": "Guests",
    }
}


@dataclass
class SpyGate:
    """An approval gate that records each request and accepts it."""

    requests: list[tuple[str, str]] = field(default_factory=list)
    # ``Prepared.recorded_only`` of each request (TASK-147).
    recorded: list[bool] = field(default_factory=list)

    async def request(self, ctx: ToolContext, tool: str, prepared: Prepared) -> bool:
        self.requests.append((ctx.agent.id, tool))
        self.recorded.append(prepared.recorded_only)
        return True


@pytest.fixture
async def gate() -> SpyGate:
    return SpyGate()


@pytest.fixture
async def h(tmp_path: Path, gate: SpyGate) -> AsyncIterator[Harness]:
    async with harness(tmp_path, approval=gate) as value:
        value.agents._code_agents = lambda: True
        yield value


@pytest.fixture
async def hr(tmp_path: Path) -> AsyncIterator[tuple[Harness, Rig]]:
    """The tool harness and a rig of real workers on its database."""
    (tmp_path / "h").mkdir()
    (tmp_path / "rig").mkdir()
    async with harness(tmp_path / "h") as value:
        value.agents._code_agents = lambda: True
        rig = await make_rig(
            tmp_path / "rig", db=value.db, client=True, executor=lambda: value.executor
        )
        try:
            yield value, rig
        finally:
            await rig.close()


def _calls(
    h: Harness,
    agent: Agent,
    *,
    shadow: bool = True,
    executor: ToolExecutor | None = None,
) -> CodeCalls:
    chosen = executor if executor is not None else h.executor
    return CodeCalls(chosen.for_code(), agent, INVOCATION, "event", shadow=shadow)


async def _rows(h: Harness, agent: Agent) -> list[dict[str, Any]]:
    return await ShadowLog(h.db).list(ShadowQuery(agent.id))


async def _all_rows(h: Harness) -> int:
    def count(conn: Any) -> int:
        return int(
            conn.execute("SELECT count(*) FROM code_shadow_writes").fetchone()[0]
        )

    return await h.db.run(count)


async def _set_definition(h: Harness, agent: Agent, **changes: Any) -> Agent:
    data = agent.definition.to_data()
    for key, value in changes.items():
        target = data
        *parents, last = key.split("__")
        for part in parents:
            target = target[part]
        target[last] = value
    return await h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


def _effects(h: Harness) -> dict[str, Any]:
    """Everything that a write would leave outside the app."""
    assert h.outputs is not None
    assert h.peers is not None
    assert h.sub_router is not None
    return {
        "service_calls": h.ha.commands_of("call_service"),
        "admin_changes": h.ha.commands_of("input_boolean/update"),
        "output_writes": h.outputs.calls,
        "output_events": h.outputs.published,
        "peer_sends": h.peers.calls,
        "peer_invocations": h.sub_router.submitted,
        "knowledge_writes": [
            c for c in h.knowledge.calls if c[0] in {"write", "delete_file"}
        ],
    }


NO_EFFECTS: dict[str, Any] = {
    "service_calls": [],
    "admin_changes": [],
    "output_writes": [],
    "output_events": [],
    "peer_sends": [],
    "peer_invocations": [],
    "knowledge_writes": [],
}


# ------------------------------------------------------------ write cases


type Setup = Callable[[Harness], Awaitable[tuple[Agent, dict[str, Any]]]]


async def _call_service(h: Harness) -> tuple[Agent, dict[str, Any]]:
    agent = await h.agent(kind="code", mode="shadow", tools__ha=CONTROL_KITCHEN)
    return agent, dict(TURN_ON)


async def _admin_change(h: Harness) -> tuple[Agent, dict[str, Any]]:
    h.ha.handlers["input_boolean/list"] = lambda _ha, _msg: [OLD_BOOLEAN]
    h.ha.handlers["input_boolean/update"] = lambda _ha, msg: {
        **OLD_BOOLEAN,
        "name": msg["name"],
    }
    agent = await h.agent(kind="code", mode="shadow", tools__ha={"level": "admin"})
    return agent, json.loads(json.dumps(ADMIN_UPDATE))


async def _output_set(h: Harness) -> tuple[Agent, dict[str, Any]]:
    assert h.outputs is not None
    agent = await h.agent(kind="code", mode="shadow", tools__self=True)
    await h.outputs.component.create(agent.id, "output", ROOM_OUTPUT)
    return agent, {"values": {"room": "Hall"}}


async def _peer_send(h: Harness) -> tuple[Agent, dict[str, Any]]:
    receiver = await h.agent(name="Receiver")
    sender = await h.agent(name="Sender", kind="code", mode="shadow", tools__peer=True)
    sender = await _set_definition(h, sender, peers__send_to=[receiver.id])
    await _set_definition(h, receiver, peers__accept_from=[sender.id])
    return sender, {"to": receiver.id, "text": "The boiler is on."}


async def _own_store(h: Harness) -> Agent:
    agent = await with_legacy_private_store(
        h.db, await h.agent(kind="code", mode="shadow")
    )
    assert agent.private_store is not None
    h.knowledge.owners[agent.private_store.id] = agent.id
    return agent


async def _shared_store(h: Harness) -> Agent:
    """A code agent with read_write access to a store that it does not own."""
    other = await h.agent(name="Other")
    assert other.private_store is not None
    h.knowledge.owners[other.private_store.id] = other.id
    agent = await with_legacy_private_store(
        h.db, await h.agent(kind="code", mode="shadow")
    )
    assert agent.private_store is not None
    return await _set_definition(
        h,
        agent,
        knowledge=[
            {"store_id": agent.private_store.id, "access": "read_write"},
            {"store_id": other.private_store.id, "access": "read_write"},
        ],
    )


def _shared_id(agent: Agent) -> str:
    assert agent.private_store is not None
    own = agent.private_store.id
    return next(a.store_id for a in agent.definition.knowledge if a.store_id != own)


def _own_id(agent: Agent) -> str:
    assert agent.private_store is not None
    return agent.private_store.id


async def _write_own(h: Harness) -> tuple[Agent, dict[str, Any]]:
    agent = await _own_store(h)
    return agent, {
        "store_id": _own_id(agent),
        "path": "model.md",
        "mode": "create",
        "content": "x",
    }


async def _delete_own(h: Harness) -> tuple[Agent, dict[str, Any]]:
    agent = await _own_store(h)
    return agent, {"store_id": _own_id(agent), "path": "model.md"}


async def _write_shared(h: Harness) -> tuple[Agent, dict[str, Any]]:
    agent = await _shared_store(h)
    return agent, {
        "store_id": _shared_id(agent),
        "path": "a.md",
        "mode": "create",
        "content": "x",
    }


async def _delete_shared(h: Harness) -> tuple[Agent, dict[str, Any]]:
    agent = await _shared_store(h)
    return agent, {"store_id": _shared_id(agent), "path": "a.md"}


@dataclass(frozen=True)
class WriteCase:
    """One write of a shadow agent. ``outcome``: ``record``, ``run`` or the
    refusal code."""

    tool: str
    setup: Setup
    outcome: str
    name: str


RECORD_CASES = [
    WriteCase("ha.call_service", _call_service, "record", "call_service"),
    WriteCase("ha.admin_change", _admin_change, "record", "admin_change"),
    WriteCase("peer.send", _peer_send, "record", "peer_send"),
]
# The outputs are the agent's own entities (TASK-150): a shadow call sets
# them as a live call does.
OWN_CASES = [WriteCase("output.set", _output_set, "run", "output_set")]
STORE_CASES = [
    WriteCase("knowledge.write", _write_own, "run", "write_own"),
    WriteCase("knowledge.delete", _delete_own, "run", "delete_own"),
    WriteCase("knowledge.write", _write_shared, "read_only", "write_shared"),
    WriteCase("knowledge.delete", _delete_shared, "read_only", "delete_shared"),
]
WRITE_CASES = RECORD_CASES + OWN_CASES + STORE_CASES
# The model tools are writes for a dry run (they cost money), and run for
# real in shadow mode: ``test_model_calls_run_for_real``.
MODEL_TOOLS = {"llm.ask", "llm.decide"}
# The operator tools (TASK-86) run for real in shadow mode: a question is an
# interaction with the operator, not a change of HA (lead decision). The
# inner call of operator.request_call takes its own shadow step:
# ``test_operator_tools_run_for_real``.
OPERATOR_TOOLS = {"operator.ask", "operator.request_call"}
# The pin tools (TASK-158) run for real too: a pin reaches the operator
# (test_operator_tools_run_for_real).
PIN_TOOLS = {"self.pin", "self.unpin"}


def test_each_write_code_tool_has_a_case() -> None:
    """A new write tool of the code set needs a shadow case here (AC2)."""
    writes = {t.name for t in ALL_TOOLS if t.name in CODE_TOOL_NAMES and t.writes}
    assert writes == (
        {c.tool for c in WRITE_CASES} | MODEL_TOOLS | OPERATOR_TOOLS | PIN_TOOLS
    )


async def test_operator_tools_run_for_real(h: Harness) -> None:
    agent, args = await _call_service(h)
    h.reset()
    calls = _calls(h, agent)
    # TASK-158: a pin reaches the operator for real, with no would-be write.
    pinned = await calls.run("self.pin", {"text": "Which room first?", "title": "Q"})
    assert pinned.ok, pinned.error
    unpinned = await calls.run("self.unpin", {"pin_id": pinned.data["pin_id"]})
    assert unpinned.ok, unpinned.error
    assert unpinned.data["changed"] is True
    assert await _rows(h, agent) == []
    # The inner write takes the shadow step: recorded, no HA call.
    inner = await calls.run(
        "operator.request_call", {"tool": "ha.call_service", "arguments": args}
    )
    assert inner.ok, inner.error
    assert set(inner.data["result"]) == {"context_id", "response"}
    assert h.ha.ha_commands() == []
    assert [r["tool"] for r in await _rows(h, agent)] == ["ha.call_service"]


# The tools of the code set without ``writes``. Each runs for real in
# shadow mode. A new code tool fails ``test_the_code_reads_are_listed``
# until someone classifies it here or as a write with a shadow case.
CODE_READS = {
    "ha.admin_read",
    "ha.find_entities",
    "ha.get_history",
    "ha.get_state",
    "ha.get_statistics",
    "knowledge.list",
    "knowledge.read",
    "knowledge.search",
    # TASK-157: reads the model catalogue of the app.
    "llm.list_models",
    "peer.list",
    "self.list_pins",
}


def test_each_tool_that_changes_ha_writes() -> None:
    """The shadow step keys on ``writes``: ``changes_ha`` must imply it."""
    assert [t.name for t in ALL_TOOLS if t.changes_ha and not t.writes] == []


def test_the_code_reads_are_listed() -> None:
    reads = {t.name for t in ALL_TOOLS if t.name in CODE_TOOL_NAMES and not t.writes}
    assert reads == CODE_READS


@pytest.mark.parametrize("case", RECORD_CASES, ids=lambda c: c.name)
async def test_a_context_without_the_flag_records_for_a_shadow_agent(
    h: Harness, case: WriteCase
) -> None:
    """Fail closed (S1): the mode comes from the definition. A context that
    a caller makes without ``force_shadow`` and without the code origin (for
    example the conversation of TASK-66.8) still records each write."""
    agent, args = await case.setup(h)
    h.reset()
    ctx = ToolContext(agent, invocation_id=INVOCATION)
    assert ctx.shadow
    result = await h.executor.execute(ctx, case.tool, args)
    assert result.ok, result.error
    assert result.recorded is not None
    assert _effects(h) == NO_EFFECTS
    assert await _rows(h, agent)


async def test_a_switch_to_shadow_takes_effect_at_the_next_call(h: Harness) -> None:
    """N2: the start definition says live, the current one says shadow."""
    agent = await h.agent(kind="code", tools__ha=CONTROL_KITCHEN)
    current = {"shadow": False}

    async def shadow_now() -> bool:
        return current["shadow"]

    calls = CodeCalls(
        h.executor.for_code(), agent, INVOCATION, "event", shadow_now=shadow_now
    )
    h.reset()
    first = await calls.run("ha.call_service", dict(TURN_ON))
    assert first.ok, first.error
    assert "shadow" not in first.data
    assert len(h.ha.commands_of("call_service")) == 1
    current["shadow"] = True
    h.reset()
    second = await calls.run("ha.call_service", dict(TURN_ON))
    assert second.recorded is not None
    # The switch holds for the rest of the invocation.
    current["shadow"] = False
    third = await calls.run("ha.call_service", dict(TURN_ON))
    assert third.recorded is not None
    assert h.ha.commands_of("call_service") == []
    assert len(await _rows(h, agent)) == 2


async def test_a_mode_that_the_app_cannot_read_is_shadow(h: Harness) -> None:
    agent = await h.agent(kind="code", tools__ha=CONTROL_KITCHEN)

    async def broken() -> bool:
        msg = "database locked"
        raise OSError(msg)

    calls = CodeCalls(
        h.executor.for_code(), agent, INVOCATION, "event", shadow_now=broken
    )
    h.reset()
    result = await calls.run("ha.call_service", dict(TURN_ON))
    assert result.recorded is not None
    assert h.ha.commands_of("call_service") == []


def _forecast_handler(h: Harness) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def forecast(_ha: Any, msg: dict[str, Any]) -> dict[str, Any]:
        calls.append(msg)
        return {"context": {"id": "c1"}, "response": {"weather.home": {"f": [1]}}}

    h.ha.handlers["call_service"] = forecast
    return calls


CONTROL_WEATHER = {"level": "control", "scope": {"entities": ["weather.home"]}}


@pytest.mark.parametrize(
    "ha", [READ_WEATHER["tools__ha"], CONTROL_WEATHER], ids=["read", "control"]
)
async def test_an_allowlisted_data_only_call_runs_for_real(
    h: Harness, ha: dict[str, Any]
) -> None:
    """The read path, and (N1) the same call on the control path."""
    calls = _forecast_handler(h)
    agent = await h.agent(kind="code", mode="shadow", tools__ha=ha)
    h.reset()
    result = await _calls(h, agent).run("ha.call_service", FORECAST)
    assert result.ok, result.error
    assert result.data["response"] == {"weather.home": {"f": [1]}}
    assert "shadow" not in result.data
    assert len(calls) == 1
    assert await _rows(h, agent) == []


async def test_a_control_call_without_return_response_records(h: Harness) -> None:
    calls = _forecast_handler(h)
    agent = await h.agent(kind="code", mode="shadow", tools__ha=CONTROL_WEATHER)
    h.reset()
    result = await _calls(h, agent).run(
        "ha.call_service", {**FORECAST, "return_response": False}
    )
    assert result.ok, result.error
    assert result.recorded is not None
    assert calls == []


@pytest.mark.parametrize("mode", ["shadow", "live"])
async def test_a_service_that_only_the_definition_permits_records(
    h: Harness, mode: str
) -> None:
    """S3: response-only is not free of side effects. In shadow mode, a
    service outside ``READ_ALLOWLIST`` records, also on the read path."""
    await _add_services(h)
    calls = _forecast_handler(h)
    agent = await h.agent(kind="code", mode=mode, **READ_LOUNGE_LIGHT)
    h.reset()
    args = _ro_call("light.lounge", "get_info", key="k")
    result = await _calls(h, agent, shadow=mode == "shadow").run(
        "ha.call_service", args
    )
    assert result.ok, result.error
    if mode == "live":
        assert len(calls) == 1
        assert await _rows(h, agent) == []
        return
    assert result.recorded is not None
    assert calls == []
    [row] = await _rows(h, agent)
    assert (row["target"], row["entities"]) == ("light.get_info", ["light.lounge"])


@pytest.mark.parametrize("case", RECORD_CASES, ids=lambda c: c.name)
async def test_a_shadow_write_is_recorded_and_never_leaves_the_app(
    h: Harness, case: WriteCase
) -> None:
    agent, args = await case.setup(h)
    assert agent.definition.mode == "shadow"
    h.reset()
    result = await _calls(h, agent).run(case.tool, args)
    assert result.ok, result.error
    assert result.recorded is not None
    assert _effects(h) == NO_EFFECTS
    rows = await _rows(h, agent)
    assert rows, "no would-be write"
    assert {r["invocation_id"] for r in rows} == {INVOCATION}
    assert {r["tool"] for r in rows} == {case.tool}
    assert {r["audit_id"] for r in rows} == {result.audit_id}
    [entry] = await h.audit.entries(agent.id)
    assert (entry.status, entry.origin, entry.invocation_id) == (
        "dry_run",
        "code",
        INVOCATION,
    )
    assert entry.decision == "allowed"


@pytest.mark.parametrize("case", RECORD_CASES, ids=lambda c: c.name)
async def test_the_same_write_in_live_mode_leaves_the_app(
    h: Harness, case: WriteCase
) -> None:
    """The control of the test above: the effect checks see a live write."""
    agent, args = await case.setup(h)
    agent = await _set_definition(h, agent, mode="live")
    h.reset()
    result = await _calls(h, agent, shadow=False).run(case.tool, args)
    assert result.ok, result.error
    assert _effects(h) != NO_EFFECTS
    assert await _rows(h, agent) == []


# The keys of a result whose value the app cannot know without the write.
# A recorded call has no HA response and no HA command result, and a
# recorded message starts no invocation, so its status is ``queued``
# (TASK-146, docs/design-code-first.md section 16). The receiver of a
# message has another ID in each harness: the test compares its name.
UNKNOWN_VALUES = {
    "ha.call_service": {"context_id"},
    "ha.admin_change": {"result"},
    "peer.send": {"invocation_id", "status", "to"},
}


@pytest.mark.parametrize("case", RECORD_CASES, ids=lambda c: c.name)
async def test_a_shadow_write_gives_the_result_of_a_live_write(
    tmp_path: Path, case: WriteCase
) -> None:
    """TASK-146 AC1 and AC5: the same write gives a result with the same
    keys and the same known values in shadow mode and in live mode. The
    JSON form has no sign of the mode."""
    results: dict[str, Any] = {}
    for mode in ("live", "shadow"):
        (tmp_path / mode).mkdir()
        async with harness(tmp_path / mode) as h:
            h.agents._code_agents = lambda: True
            agent, args = await case.setup(h)
            if mode == "live":
                agent = await _set_definition(h, agent, mode="live")
            result = await _calls(h, agent, shadow=mode == "shadow").run(
                case.tool, args
            )
            assert result.ok, result.error
            assert (result.recorded is not None) == (mode == "shadow")
            results[mode] = result.to_data()
    live, shadow = results["live"], results["shadow"]
    assert "shadow" not in json.dumps(shadow)
    assert set(shadow) == set(live) == {"ok", "data"}
    assert set(shadow["data"]) == set(live["data"])
    skip = UNKNOWN_VALUES[case.tool]
    known = {k: v for k, v in live["data"].items() if k not in skip}
    assert {k: shadow["data"][k] for k in known} == known
    if case.tool == "peer.send":
        assert shadow["data"]["to"]["name"] == live["data"]["to"]["name"]
        assert shadow["data"]["status"] == "queued"


async def test_an_unchanged_output_is_a_confirmation_in_shadow_mode(
    h: Harness,
) -> None:
    """TASK-146: output.set tells a change from a confirmation in shadow
    mode as in live mode."""
    agent, args = await _output_set(h)
    calls = _calls(h, agent)
    first = await calls.run("output.set", args)
    assert (first.data["changed"], first.data["confirmed"]) == (["room"], [])
    again = await calls.run("output.set", args)
    assert (again.data["changed"], again.data["confirmed"]) == ([], ["room"])
    other = await calls.run("output.set", {"values": {"room": "Attic"}})
    assert (other.data["changed"], other.data["confirmed"]) == (["room"], [])


@pytest.mark.parametrize("case", OWN_CASES, ids=lambda c: c.name)
async def test_a_shadow_output_write_reaches_ha(h: Harness, case: WriteCase) -> None:
    """TASK-150 AC1: the outputs are the agent's own entities. output.set
    of a shadow agent sets the value as in live mode, with no would-be
    write. A context without the flag (the conversation) does the same."""
    assert h.outputs is not None
    agent, args = await case.setup(h)
    assert agent.definition.mode == "shadow"
    for ctx_calls in (
        _calls(h, agent).run,
        lambda tool, a: h.executor.execute(
            ToolContext(agent, invocation_id=INVOCATION), tool, a
        ),
    ):
        h.reset()
        result = await ctx_calls(case.tool, args)
        assert result.ok, result.error
        assert result.recorded is None
        assert "shadow" not in json.dumps(result.to_data())
        assert [c[:2] for c in h.outputs.calls] == [("set_values", agent.id)]
    assert await _rows(h, agent) == []
    entries = await h.audit.entries(agent.id)
    assert {e.status for e in entries} == {"ok"}


async def test_a_default_conversation_command_records_an_output(
    h: Harness,
) -> None:
    """The default call of a conversation command (``record_own``)
    changes no data, so output.set records the value there."""
    agent, args = await _output_set(h)
    h.reset()
    ctx = ToolContext(agent, invocation_id=INVOCATION, record_own=True)
    result = await h.executor.execute(ctx, "output.set", args)
    assert result.ok, result.error
    assert result.recorded is not None
    assert _effects(h) == NO_EFFECTS
    [row] = await _rows(h, agent)
    assert (row["kind"], row["target"], row["value"]) == ("output", "room", "Hall")


async def test_a_recorded_output_write_keeps_its_attributes(h: Harness) -> None:
    """TASK-152: a recorded write keeps its attributes in the row and in
    the shadow write history. The same value with other attributes is a
    change; the same value and attributes are a confirmation."""
    agent, _ = await _output_set(h)
    ctx = ToolContext(agent, invocation_id=INVOCATION, record_own=True)
    args = {"values": {"room": "Hall"}, "attributes": {"room": {"source": "a"}}}
    first = await h.executor.execute(ctx, "output.set", args)
    assert first.ok, first.error
    assert first.data["changed"] == ["room"]
    again = await h.executor.execute(ctx, "output.set", args)
    assert (again.data["changed"], again.data["confirmed"]) == ([], ["room"])
    other = {"values": {"room": "Hall"}, "attributes": {"room": {"source": "b"}}}
    third = await h.executor.execute(ctx, "output.set", other)
    assert third.data["changed"] == ["room"]
    rows = await _rows(h, agent)
    assert rows[0]["arguments"]["attributes"] == {"source": "b"}

    def shadow_history(conn: Any) -> list[str | None]:
        return [
            r[0]
            for r in conn.execute(
                "SELECT attributes FROM output_writes WHERE shadow = 1 ORDER BY id"
            )
        ]

    assert await h.db.run(shadow_history) == [
        '{"source": "a"}',
        '{"source": "a"}',
        '{"source": "b"}',
    ]


async def test_a_recorded_write_compares_values_by_equality(h: Harness) -> None:
    """Review of TASK-152: as in live mode, 21.0 then 21 with the same
    attributes is a confirmation, and {"a": 1} then {"a": true} is a
    change."""
    assert h.outputs is not None
    agent = await h.agent(kind="code", mode="shadow", tools__self=True)
    await h.outputs.component.create(agent.id, "output", TEMP_OUTPUT)
    ctx = ToolContext(agent, invocation_id=INVOCATION, record_own=True)

    async def write(value: Any, attributes: dict[str, Any]) -> Any:
        args = {"values": {"temp": value}, "attributes": {"temp": attributes}}
        result = await h.executor.execute(ctx, "output.set", args)
        assert result.ok, result.error
        return (result.data["changed"], result.data["confirmed"])

    assert await write(21.0, {"a": 1}) == (["temp"], [])
    assert await write(21, {"a": 1}) == ([], ["temp"])
    assert await write(21, {"a": True}) == (["temp"], [])


async def test_a_refused_shadow_write_does_not_name_the_mode(h: Harness) -> None:
    """TASK-146: a write to a shared store fails as a write to a store with
    read access only. The code and the text do not name shadow mode."""
    agent, args = await _write_shared(h)
    result = await _calls(h, agent).run("knowledge.write", args)
    assert not result.ok
    assert result.error_code == "read_only"
    assert "shadow" not in json.dumps(result.to_data())


async def test_the_rows_hold_the_target_and_the_arguments(h: Harness) -> None:
    """AC3: each row has the time, the invocation ID and the arguments."""
    agent, args = await _call_service(h)
    await _calls(h, agent).run("ha.call_service", args)
    admin, admin_args = await _admin_change(h)
    await _calls(h, admin).run("ha.admin_change", admin_args)
    sender, peer_args = await _peer_send(h)
    await _calls(h, sender).run("peer.send", peer_args)

    [call] = await _rows(h, agent)
    assert (call["kind"], call["target"], call["entities"]) == (
        "ha_write",
        "light.turn_on",
        ["light.kitchen"],
    )
    assert call["arguments"]["domain"] == "light"
    assert call["arguments"]["service"] == "turn_on"
    assert call["created_at"].endswith("+00:00")
    [change] = await _rows(h, admin)
    assert (change["kind"], change["target"]) == ("ha_write", "input_boolean/update")
    assert change["arguments"] == ADMIN_UPDATE["command"]
    [message] = await _rows(h, sender)
    assert (message["kind"], message["target"]) == ("peer_message", peer_args["to"])
    # The audit request has the length only; the row keeps the text.
    assert message["arguments"]["text"] == "The boiler is on."
    assert message["arguments"]["text_chars"] == len("The boiler is on.")


async def test_a_large_call_keeps_its_size_only(h: Harness) -> None:
    agent = await h.agent(kind="code", mode="shadow")
    ctx = ToolContext(agent, invocation_id=INVOCATION, origin="code")
    big = ShadowEntry("write", None, {"note": "x" * (MAX_ARGUMENT_CHARS + 10)})
    small = ShadowEntry("write", None, {"note": "x"})
    await ShadowLog(h.db).record(ctx, "probe", [big, small], None)
    rows = await _rows(h, agent)  # newest first
    assert [r["arguments"] for r in reversed(rows)] == [
        {"cut": True, "chars": len(json.dumps(dict(big.arguments)))},
        {"note": "x"},
    ]


@pytest.mark.parametrize("case", STORE_CASES, ids=lambda c: c.name)
async def test_a_store_write_runs_on_an_own_store_only(
    h: Harness, case: WriteCase
) -> None:
    agent, args = await case.setup(h)
    h.reset()
    result = await _calls(h, agent).run(case.tool, args)
    writes = _effects(h)["knowledge_writes"]
    if case.outcome == "run":
        assert result.ok, result.error
        assert "shadow" not in (result.data or {})
        assert [w[1] for w in writes] == [args["store_id"]]
    else:
        assert result.error_code == case.outcome
        assert writes == []
        [entry] = await h.audit.entries(agent.id)
        assert entry.reason_code == "read_only"
    assert await _rows(h, agent) == []


async def test_reads_run_for_real(h: Harness) -> None:
    agent = await h.agent(kind="code", mode="shadow", tools__ha=CONTROL_KITCHEN)
    read = await _calls(h, agent).run("ha.get_state", {"entity_id": ["light.kitchen"]})
    assert read.ok, read.error
    assert read.data
    assert "shadow" not in read.data
    assert await _rows(h, agent) == []


@pytest.mark.parametrize("tool", sorted(MODEL_TOOLS))
async def test_model_calls_run_for_real(h: Harness, tool: str) -> None:
    agent = await h.agent(
        kind="code",
        mode="shadow",
        tools__self=True,
    )
    args = (
        {"model": agent.definition.models.chat.model_dump(), "question": "Warm?"}
        if tool == "llm.ask"
        else {"model": DECIDER, "values": {}, "questions": DECIDE_ACTION["questions"]}
    )
    h.reset()
    result = await _calls(h, agent).run(tool, args)
    assert result.ok, result.error
    assert "shadow" not in result.data
    assert [c[0] for c in h.models.calls] == [tool.removeprefix("llm.")]
    assert await _rows(h, agent) == []


async def test_a_shadow_write_without_a_recorder_fails_closed(h: Harness) -> None:
    agent, args = await _call_service(h)
    bare = ToolExecutor(replace(h.executor.env, shadow=None), h.audit)
    h.reset()
    result = await _calls(h, agent, executor=bare).run("ha.call_service", args)
    assert result.error_code == "write_unavailable"
    assert _effects(h) == NO_EFFECTS


async def test_a_failed_record_fails_the_call(h: Harness) -> None:
    agent, args = await _call_service(h)

    class Broken:
        async def record(self, *_: Any) -> None:
            msg = "disk full"
            raise OSError(msg)

    broken = ToolExecutor(replace(h.executor.env, shadow=Broken()), h.audit)
    h.reset()
    result = await _calls(h, agent, executor=broken).run("ha.call_service", args)
    assert result.error_code == "write_unavailable"
    assert _effects(h) == NO_EFFECTS
    [entry] = await h.audit.entries(agent.id)
    assert entry.status == "error"


# ------------------------------------------------------------ AC4: checks


# One case for each error code. The full set of the code tools runs in
# test_code_calls.py, and the full set of all tools in test_tool_executor.py.
@pytest.mark.parametrize(
    "case", one_per_code(CODE_CASES), ids=lambda c: f"{c.tool}-{c.code}"
)
async def test_an_out_of_scope_call_in_shadow_mode_is_refused(
    h: Harness, gate: SpyGate, case: Case
) -> None:
    """A sample of the cases of ``test_code_calls.py``, with the mode
    shadow."""
    shadow_case = Case(
        case.tool,
        case.args,
        case.code,
        {**case.definition, "mode": "shadow"},
        case.setup,
    )
    agent = await _agent_for(h, shadow_case)
    assert agent.definition.mode == "shadow"
    args = _resolve_args(agent, case.args)
    h.reset()
    result = await _calls(h, agent).run(case.tool, args)
    assert not result.ok
    assert result.error_code == case.code, result.error
    assert _effects(h) == NO_EFFECTS
    assert h.ha.ha_commands() == []
    assert gate.requests == []
    assert await _all_rows(h) == 0


@pytest.mark.parametrize("ref", ["services", "tools", "entities"])
async def test_a_write_that_needs_approval_takes_the_live_flow_in_shadow_mode(
    h: Harness, gate: SpyGate, ref: str
) -> None:
    """TASK-147 AC4: a call that needs approval gets the same results in
    both modes. A call from code fails with ``approval_required``. A call
    that can wait goes to the approver, who sees that a shadow write is
    recorded only. After the accept, the shadow write is recorded and does
    not reach HA."""
    rules: dict[str, Any] = {
        "services": {"approval__services": ["light.turn_on"]},
        "tools": {"approval__tools": ["ha.call_service"]},
        "entities": {"approval__entities": ["light.kitchen"]},
    }[ref]
    seen: dict[str, list[Any]] = {}
    for mode in ("live", "shadow"):
        agent = await h.agent(
            kind="code", mode=mode, tools__ha=CONTROL_KITCHEN, **rules
        )
        h.reset()
        gate.requests.clear()
        gate.recorded.clear()
        coded = await _calls(h, agent, shadow=mode == "shadow").run(
            "ha.call_service", TURN_ON
        )
        assert coded.error_code == "approval_required"
        assert gate.requests == []
        waited = await h.executor.execute(
            ToolContext(agent, invocation_id=INVOCATION), "ha.call_service", TURN_ON
        )
        assert waited.ok, waited.error
        assert gate.requests == [(agent.id, "ha.call_service")]
        assert gate.recorded == [mode == "shadow"]
        seen[mode] = [
            coded.error_code,
            coded.error,
            sorted(waited.to_data()),
            sorted(waited.data),
        ]
        if mode == "shadow":
            assert _effects(h) == NO_EFFECTS
            [row] = await _rows(h, agent)
            assert row["target"] == "light.turn_on"
            assert waited.recorded is not None
        else:
            assert len(h.ha.commands_of("call_service")) == 1
            assert await _rows(h, agent) == []
    assert seen["live"] == seen["shadow"]


async def test_an_output_write_that_needs_approval_waits_in_shadow_mode(
    h: Harness, gate: SpyGate
) -> None:
    """TASK-147 AC4 and the TASK-150 review: output.set runs for real in
    shadow mode, so its approval is a real approval. The approver is not
    told that it is recorded only."""
    assert h.outputs is not None
    agent, args = await _output_set(h)
    agent = await _set_definition(h, agent, approval__tools=["output.set"])
    h.reset()
    coded = await _calls(h, agent).run("output.set", args)
    assert coded.error_code == "approval_required"
    assert gate.requests == []
    waited = await h.executor.execute(
        ToolContext(agent, invocation_id=INVOCATION), "output.set", args
    )
    assert waited.ok, waited.error
    assert gate.requests == [(agent.id, "output.set")]
    assert gate.recorded == [False]
    assert [c[:2] for c in h.outputs.calls] == [("set_values", agent.id)]
    assert await _rows(h, agent) == []


async def test_a_refused_shadow_write_reaches_no_approver(
    h: Harness, gate: SpyGate
) -> None:
    """A shadow write that fails (a shared store is read-only) fails
    before the approval: the approver never gets a request that cannot
    run."""
    agent, args = await _write_shared(h)
    agent = await _set_definition(h, agent, approval__tools=["knowledge.*"])
    h.reset()
    result = await h.executor.execute(
        ToolContext(agent, invocation_id=INVOCATION), "knowledge.write", args
    )
    assert result.error_code == "read_only"
    assert gate.requests == []
    assert _effects(h) == NO_EFFECTS


async def test_a_shadow_output_needs_a_valid_value(h: Harness) -> None:
    agent, _ = await _output_set(h)
    result = await _calls(h, agent).run("output.set", {"values": {"room": 3}})
    assert result.error_code == "invalid_value"
    unknown = await _calls(h, agent).run("output.set", {"values": {"zone": "x"}})
    assert unknown.error_code == "unknown_output"
    assert await _rows(h, agent) == []


# ------------------------------------------------------------ AC1: no change


def test_a_pipeline_agent_cannot_be_in_shadow_mode() -> None:
    with pytest.raises(ValidationError, match="only for agents of the kind 'code'"):
        AgentDefinition.from_json(json.dumps(definition(mode="shadow")))
    data = AgentDefinition.from_json(json.dumps(definition()))
    assert data.mode == "live"
    code = AgentDefinition.from_json(json.dumps(definition(kind="code", mode="shadow")))
    assert code.mode == "shadow"
    # TASK-147: the mode is not in the core of agent.toml.
    assert core_block(code) == core_block(code.model_copy(update={"mode": "live"}))


async def test_a_pipeline_agent_write_is_unchanged(h: Harness) -> None:
    """A turn of a pipeline agent: the call reaches HA, with no row."""
    agent = await h.agent(tools__ha=CONTROL_KITCHEN)
    h.reset()
    result = await h.call(agent, "ha.call_service", TURN_ON)
    assert result.ok, result.error
    assert "shadow" not in result.data
    assert len(h.ha.commands_of("call_service")) == 1
    assert await _all_rows(h) == 0
    [entry] = await h.audit.entries(agent.id)
    assert entry.status == "ok"


async def test_a_pipeline_test_invocation_keeps_its_dry_run(
    h: Harness, gate: SpyGate
) -> None:
    """The approval refusal of code moved before the dry run. A pipeline
    test invocation still gets the dry-run answer with needs_approval."""
    agent = await h.agent(tools__ha=CONTROL_KITCHEN, approval__services=["light.*"])
    h.reset()
    result = await h.call(agent, "ha.call_service", TURN_ON, dry_run=True)
    assert result.ok, result.error
    assert result.data["dry_run"] is True
    assert result.data["needs_approval"] is True
    assert gate.requests == []
    assert h.ha.commands_of("call_service") == []
    assert await _all_rows(h) == 0


async def test_the_invocation_data_has_the_mode() -> None:
    """The mode of the invocation data is live or test. A shadow agent gets
    live (TASK-146): the runtime test above checks it end to end."""
    from datetime import UTC, datetime  # noqa: PLC0415 - local to the test

    data = invocation_data(
        invocation_id="i",
        agent_id="a",
        kind="event",
        now=datetime.now(UTC),
        mode="live",
        commit=None,
        dirty=False,
        text=None,
        data={},
        caller={},
        result_schema=None,
    )
    assert data["mode"] == "live"


# ------------------------------------------------------------ the runtime


FLOW = {"flow": OutputSpec(key="flow", name="Flow", platform="sensor", unit="°C")}
RETURNS_OUTPUTS = """
def handle(inv):
    return {"outputs": {"flow": 41.5}, "log": inv["mode"]}
"""


async def test_the_outputs_of_a_shadow_result_are_set(
    hr: tuple[Harness, Rig],
) -> None:
    """TASK-150 AC1: the outputs of a valid result are the agent's own
    entities, so shadow mode sets them as live mode does, with no row."""
    h, rig = hr
    agent = await rig.add_agent(mode="shadow")
    rig.specs[agent.id] = FLOW
    rig.handler(agent, RETURNS_OUTPUTS)
    outcome = await rig.invoke(agent, "inv-out")
    assert outcome.ok, outcome.record
    record = outcome.record
    assert (record.mode, record.status, record.failure) == ("shadow", "ok", None)
    # TASK-146: the code sees live; only the record keeps shadow.
    assert record.log == "live"
    assert record.outputs == {"flow": 41.5}
    assert rig.set_values == [(agent.id, {"flow": 41.5})]
    assert await _rows(h, agent) == []


async def test_the_outputs_of_a_live_result_are_set(hr: tuple[Harness, Rig]) -> None:
    """The control: a live code agent sets its outputs and has no row."""
    h, rig = hr
    agent = await rig.add_agent()
    rig.specs[agent.id] = FLOW
    rig.handler(agent, RETURNS_OUTPUTS)
    outcome = await rig.invoke(agent, "inv-live")
    assert outcome.ok, outcome.record
    assert (outcome.record.mode, outcome.record.log) == ("live", "live")
    assert rig.set_values == [(agent.id, {"flow": 41.5})]
    assert await _rows(h, agent) == []


async def test_a_switch_to_shadow_during_an_invocation_sets_the_outputs(
    hr: tuple[Harness, Rig],
) -> None:
    """N2, TASK-150: the snapshot says live, but the current definition says
    shadow. The outputs of the result are still set, with no row."""
    from hagent_app.router.models import InvocationRequest  # noqa: PLC0415

    h, rig = hr
    agent = await rig.add_agent()
    rig.specs[agent.id] = FLOW
    rig.handler(agent, RETURNS_OUTPUTS)
    await _set_definition(h, agent, mode="shadow")
    outcome = await rig.runtime.invoke(
        agent, "inv-switch", InvocationRequest(agent.id, "event")
    )
    assert outcome.ok, outcome.record
    assert rig.set_values == [(agent.id, {"flow": 41.5})]
    assert await _rows(h, agent) == []


async def test_python_in_shadow_mode_gets_live_results(
    hr: tuple[Harness, Rig],
) -> None:
    """End to end: the client library in a real worker. The call passes the
    checks, returns the result of a live call (TASK-146), and never reaches
    HA."""
    h, rig = hr
    agent = await rig.add_agent(
        mode="shadow", tools={"ha": CONTROL_KITCHEN, "self": True}
    )
    rig.handler(
        agent,
        """
from hagent import ha
def handle(inv):
    done = ha.call_service(
        domain="light", service="turn_on", target={"entity_id": "light.kitchen"}
    )
    state = ha.get_state(entity_id=["light.kitchen"])
    return {"log": {"keys": sorted(done), "read": bool(state)}}
""",
    )
    h.reset()
    outcome = await rig.invoke(agent, "inv-py")
    assert outcome.ok, outcome.record
    assert outcome.record.log == {"keys": ["context_id", "response"], "read": True}
    assert h.ha.commands_of("call_service") == []
    [row] = await _rows(h, agent)
    assert (row["target"], row["invocation_id"]) == ("light.turn_on", "inv-py")


# ------------------------------------------------------------ the API


class _Request:
    def __init__(self, agent_id: str, **query: str) -> None:
        self.match_info = {"agent_id": agent_id}
        self.query = query


async def _api(h: Harness, agent_id: str, **query: str) -> Any:
    api = CodeApi(lambda: h.db)
    response = await api.shadow_writes(_Request(agent_id, **query))  # type: ignore[arg-type]
    return json.loads(response.text or "null")


def test_the_app_registers_the_list_route() -> None:
    """N7: ``app.py`` registers the route in the full app."""
    from hagent_app.app import default_components  # noqa: PLC0415
    from hagent_app.http import HttpServer  # noqa: PLC0415

    http = default_components()[-1]
    assert isinstance(http, HttpServer)
    paths = {r.canonical for r in http.make_app().router.resources()}
    assert "/api/agents/{agent_id}/shadow/writes" in paths


async def test_the_list_route_answers_through_the_router(h: Harness) -> None:
    """N7: the route through the aiohttp router: 503 ``not_ready`` without
    a database, then the rows."""
    from aiohttp.test_utils import TestClient, TestServer  # noqa: PLC0415
    from hagent_app.http import HttpServer  # noqa: PLC0415

    agent, args = await _call_service(h)
    await _calls(h, agent).run("ha.call_service", args)
    ready: dict[str, Any] = {"db": None}
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(CodeApi(lambda: ready["db"]).routes())
    path = f"/api/agents/{agent.id}/shadow/writes"
    async with TestClient(TestServer(http.make_app())) as client:
        resp = await client.get(path)
        assert resp.status == 503
        assert (await resp.json())["error"]["code"] == "not_ready"
        ready["db"] = h.db
        resp = await client.get(path, params={"limit": "5"})
        assert resp.status == 200
        [row] = (await resp.json())["writes"]
    assert row["target"] == "light.turn_on"


async def test_the_api_lists_the_would_be_writes(h: Harness) -> None:
    agent, args = await _call_service(h)
    await _calls(h, agent).run("ha.call_service", args)
    await _calls(h, agent).run("ha.call_service", args)
    rows = (await _api(h, agent.id))["writes"]
    assert len(rows) == 2
    assert rows[0]["id"] > rows[1]["id"]
    assert set(rows[0]) == {
        "id",
        "agent_id",
        "invocation_id",
        "created_at",
        "kind",
        "tool",
        "target",
        "entities",
        "arguments",
        "value",
        "audit_id",
    }
    assert (await _api(h, agent.id, limit="1"))["writes"] == rows[:1]
    page = await _api(h, agent.id, before=str(rows[0]["id"]))
    assert page["writes"] == rows[1:]
    assert (await _api(h, agent.id, kind="output"))["writes"] == []
    assert (await _api(h, agent.id, invocation_id=INVOCATION))["writes"] == rows
    assert (await _api(h, agent.id, invocation_id="other"))["writes"] == []
    first = rows[1]["created_at"]
    since = await _api(h, agent.id, since=first)
    assert {r["id"] for r in since["writes"]} == {r["id"] for r in rows}
    assert (await _api(h, agent.id, until=first))["writes"] == []
    # Another offset names the same time.
    assert (await _api(h, agent.id, since="2000-01-01T01:00:00+01:00"))[
        "writes"
    ] == rows
    other = await h.agent(name="Other")
    assert (await _api(h, other.id))["writes"] == []


@pytest.mark.parametrize(
    "query",
    [
        {"kind": "other"},
        {"limit": "0"},
        {"limit": "1001"},
        {"limit": "x"},
        {"before": "-1"},
        {"since": "yesterday"},
        {"since": "2026-11-28T00:00:00"},
        {"invocation_id": "x" * 65},
    ],
)
async def test_the_api_refuses_a_bad_query(h: Harness, query: dict[str, str]) -> None:
    from hagent_app.http.errors import ApiError  # noqa: PLC0415 - local to the test

    agent = await h.agent(kind="code", mode="shadow")
    with pytest.raises(ApiError) as caught:
        await _api(h, agent.id, **query)
    assert (caught.value.status, caught.value.code) == (400, "invalid_query")


async def test_the_api_refuses_an_unknown_agent(h: Harness) -> None:
    from hagent_app.http.errors import ApiError  # noqa: PLC0415 - local to the test

    with pytest.raises(ApiError) as caught:
        await _api(h, "0" * 32)
    assert (caught.value.status, caught.value.code) == (404, "agent_not_found")


async def test_with_code_agents_off_a_shadow_agent_does_not_run(
    hr: tuple[Harness, Rig],
) -> None:
    """AC1: with the flag off, the router never reaches the runtime, also for
    an agent in shadow mode, and the app records no would-be write."""
    from hagent_app.app import AppContext  # noqa: PLC0415 - local to the test
    from hagent_app.config import Config  # noqa: PLC0415
    from hagent_app.router.component import RouterComponent  # noqa: PLC0415
    from hagent_app.router.models import InvocationRequest  # noqa: PLC0415

    h, rig = hr
    agent = await rig.add_agent(mode="shadow")
    rig.specs[agent.id] = FLOW
    rig.handler(agent, RETURNS_OUTPUTS)
    rig.flag[0] = False
    config = Config(ha_url="http://127.0.0.1:1", ha_token="t", data_dir=rig.base)  # noqa: S106
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = rig.runtime  # type: ignore[assignment]  # no chat or test here
    await router.start(AppContext(config, rig.db, None, None, "test"))  # type: ignore[arg-type]
    try:
        result = await router.invoke(InvocationRequest(agent.id, "event"))
    finally:
        await router.stop()
    assert result.error_code == "code_runtime_missing"
    assert rig.runtime.live_workers() == {}
    assert rig.set_values == []
    assert await _all_rows(h) == 0
