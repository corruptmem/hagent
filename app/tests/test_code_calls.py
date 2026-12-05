"""Tests of the calls of the client library (TASK-66.5, design-code-first 10).

The tests prove the security of a call from Python:

- each call goes through the executor of ``for_code``: the scope check of
  each code tool refuses an out-of-scope call before HA or a store sees it
  (the cases of ``test_tool_executor.py``, run with the origin ``code``);
- the agent ID and the invocation ID come from the channel only;
- a call that needs approval fails with ``approval_required`` and never
  reaches the approval gate;
- a call outside an active invocation fails with ``no_invocation`` in the
  library, and a raw call frame between invocations stops the worker;
- replies that the worker does not read stop it (``reply_buffer``);
- a frame with a number that is not finite stops the worker;
- the call limits of the worker, and the guard of the invocation, apply;
- the audit log records each call with the origin ``code``;
- with ``code_agents`` off, nothing changes for pipeline agents.

The real-worker tests run the worker of ``helpers.code`` with the client
library in its build, against the tool harness of ``helpers.tools``.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.code import calls as calls_module
from hagent_app.code import worker as worker_module
from hagent_app.code.calls import CodeCalls
from hagent_app.guardrails.runtime import (
    InvocationGuard,
    current_guard,
    start_invocation,
)
from hagent_app.sandbox.launcher import SANDBOX_ENV, WORKER_ENV
from hagent_app.tools.audit import AuditCall
from hagent_app.tools.base import ApprovalOutcome, Prepared, ToolContext
from hagent_app.tools.executor import (
    ALL_TOOLS,
    CODE_ORIGIN,
    CODE_TOOL_NAMES,
)
from helpers.code import Rig, make_rig
from helpers.tools import Harness, harness
from test_tool_executor import (
    CASES,
    DECIDE_ACTION,
    DECIDER,
    FILTER_TOOLS,
    NOT_SCOPE_CODES,
    STRONG,
    Case,
    _agent_for,
    _resolve_args,
)

# The refusals of an output file that come after the kind check.
WORKSPACE_CODES = {"workspace_off", "output_format", "workspace_path"}
# The self tools whose code form is an llm tool.
_LLM = {"self.ask_model": "llm.ask", "self.decide": "llm.decide"}


def _code_case(case: Case) -> Case | None:
    """The form of a case of ``test_tool_executor.py`` for a code agent."""
    tool = _LLM.get(case.tool, case.tool)
    if tool not in CODE_TOOL_NAMES:
        return None
    if tool.startswith(("llm.", "operator.")) and case.code == "tool_off":
        # The llm and operator tools are on for each code agent.
        return None
    # Code cannot wait for a person: approval_required, not the gate.
    expected = "approval_required" if case.code == "approval_unavailable" else case.code
    if "output_file" in case.args and expected in WORKSPACE_CODES:
        # A code agent has no analysis workspace (TASK-66.17): each
        # output_file is refused before the checks of the workspace.
        expected = "output_file_retired"
    definition = {**case.definition, "kind": "code"}
    return Case(tool, case.args, expected, definition, case.setup)


CODE_CASES = [c for c in map(_code_case, CASES) if c is not None]
# operator.request_call (TASK-86): an inner call out of scope fails with its
# own code, and neither call reaches HA, a store or the approval gate.
CODE_CASES += [
    Case(
        "operator.request_call",
        {"tool": c.tool, "arguments": c.args},
        c.code,
        c.definition,
        c.setup,
    )
    for c in CODE_CASES
    if c.tool in {"ha.call_service", "knowledge.write", "peer.send"}
    and c.code not in NOT_SCOPE_CODES | {"approval_required"}
][:6]
CODE_CASES += [
    Case(
        "operator.request_call",
        {"tool": "operator.ask", "arguments": {"question": "q"}},
        "invalid_arguments",
        {"kind": "code"},
    ),
    Case(
        "operator.request_call",
        {"tool": "sandbox.run", "arguments": {}},
        "unknown_tool",
        {"kind": "code"},
    ),
]


@dataclass
class SpyGate:
    """An approval gate that records each request and accepts it."""

    requests: list[tuple[str, str]] = field(default_factory=list)

    async def request(self, ctx: ToolContext, tool: str, prepared: Prepared) -> bool:
        self.requests.append((ctx.agent.id, tool))
        return True


@pytest.fixture
async def gate() -> SpyGate:
    return SpyGate()


@pytest.fixture
async def h(tmp_path: Path, gate: SpyGate) -> AsyncIterator[Harness]:
    async with harness(tmp_path, approval=gate) as value:
        # The harness makes code agents as with the setting code_agents on.
        value.agents._code_agents = lambda: True
        yield value


@pytest.fixture
async def hr(tmp_path: Path, gate: SpyGate) -> AsyncIterator[tuple[Harness, Rig]]:
    """The tool harness and a rig of real workers on its database."""
    (tmp_path / "h").mkdir()
    (tmp_path / "rig").mkdir()
    async with harness(tmp_path / "h", approval=gate) as value:
        value.agents._code_agents = lambda: True
        rig = await make_rig(
            tmp_path / "rig", db=value.db, client=True, executor=lambda: value.executor
        )
        try:
            yield value, rig
        finally:
            await rig.close()


def _calls(h: Harness, agent: Agent, invocation_id: str = "inv-code") -> CodeCalls:
    return CodeCalls(h.executor.for_code(), agent, invocation_id, "event")


def code(text: str) -> str:
    return text.strip() + "\n"


# ------------------------------------------------------------ the tool set


def test_the_code_tools_exist_and_the_origin_matches() -> None:
    assert {t.name for t in ALL_TOOLS} >= CODE_TOOL_NAMES
    assert calls_module.CODE_ORIGIN == CODE_ORIGIN


def test_each_code_tool_has_an_out_of_scope_case_from_code() -> None:
    covered = {c.tool for c in CODE_CASES if c.code not in NOT_SCOPE_CODES}
    filters = {t for t in FILTER_TOOLS if t in CODE_TOOL_NAMES}
    # The pin tools (TASK-158) filter by the invocation agent: a message or
    # pin of another agent is not_found
    # (test_pin_tools.test_an_agent_cannot_touch_pins_of_another_agent).
    # operator.ask is retired: each call fails.
    pins = {"self.pin", "self.unpin", "self.list_pins"}
    assert CODE_TOOL_NAMES - covered == filters | {"operator.ask"} | pins
    assert filters == {"peer.list"}


@pytest.mark.parametrize("case", CODE_CASES, ids=lambda c: f"{c.tool}-{c.code}")
async def test_an_out_of_scope_call_from_code_never_reaches_ha_or_a_store(
    h: Harness, gate: SpyGate, case: Case
) -> None:
    agent = await _agent_for(h, case)
    assert agent.definition.kind == "code"
    args = _resolve_args(agent, case.args)
    h.reset()
    files = h.workspace_files()
    result = await _calls(h, agent).run(case.tool, args)
    assert not result.ok
    assert result.error_code == case.code, result.error
    assert h.ha.ha_commands() == []
    assert h.store_calls() == []
    assert h.outputs is not None
    assert h.outputs.published == []
    assert h.workspace_files() == files
    assert gate.requests == []
    entries = await h.audit.entries(agent.id)
    # The inner call of operator.request_call (TASK-86) is the denied row;
    # a refusal of the outer arguments denies the outer call itself.
    inner = case.tool == "operator.request_call" and case.code != "invalid_arguments"
    denied = [e for e in entries if e.decision == "denied"]
    assert denied[0].reason_code == case.code
    assert denied[0].tool == (case.args["tool"] if inner else case.tool)
    assert {e.origin for e in entries} == {"code"}
    assert {e.invocation_id for e in entries} == {"inv-code"}


async def test_peer_list_from_code_uses_the_invocation_agent(h: Harness) -> None:
    """peer.list takes no agent ID: an agent_id argument fails, and the list
    is the list of the invocation agent."""
    agent = await h.agent(kind="code", tools__peer=True)
    calls = _calls(h, agent)
    refused = await calls.run("peer.list", {"agent_id": "another-agent"})
    assert refused.error_code == "invalid_arguments"
    listed = await calls.run("peer.list", {})
    assert listed.ok, listed.error
    assert h.peers is not None
    assert all(call[1] == agent.id for call in h.peers.calls), h.peers.calls


async def test_operator_ask_from_code_names_self_pin(h: Harness) -> None:
    """TASK-158: operator.ask is retired. A call from code fails with
    ``tool_removed`` and names self.pin. self.pin takes no agent ID: the pin
    belongs to the invocation agent."""
    agent = await h.agent(kind="code")
    calls = _calls(h, agent)
    asked = await calls.run("operator.ask", {"question": "Which room?"})
    assert asked.error_code == "tool_removed"
    assert "self.pin" in (asked.error or "")
    refused = await calls.run(
        "self.pin", {"text": "Which room?", "title": "Room", "agent_id": "x"}
    )
    assert refused.error_code == "invalid_arguments"
    pinned = await calls.run("self.pin", {"text": "Which room?", "title": "Room"})
    assert pinned.ok, pinned.error
    owners = await h.db.run(
        lambda c: [r[0] for r in c.execute("SELECT agent_id FROM code_pins")]
    )
    assert owners == [agent.id]


async def test_request_call_files_a_held_call_and_never_runs_it(
    h: Harness, gate: SpyGate
) -> None:
    """A call from code that needs approval goes to the gate with a deferred
    context only through operator.request_call (TASK-86)."""
    agent = await h.agent(
        kind="code",
        tools__ha={"level": "control", "scope": {"areas": ["kitchen"]}},
        approval__services=["light.turn_on"],
    )
    calls = _calls(h, agent)
    call = {
        "domain": "light",
        "service": "turn_on",
        "target": {"entity_id": "light.kitchen"},
    }
    plain = await calls.run("ha.call_service", call)
    assert plain.error_code == "approval_required"
    assert gate.requests == []
    seen: list[ToolContext] = []

    async def pending(ctx: ToolContext, tool: str, prepared: Prepared) -> Any:
        seen.append(ctx)
        return ApprovalOutcome(
            False, "approval_pending", "filed as r1", request_id="r1"
        )

    gate.request = pending  # type: ignore[method-assign]
    h.reset()
    filed = await calls.run(
        "operator.request_call", {"tool": "ha.call_service", "arguments": call}
    )
    assert filed.error_code == "approval_pending"
    assert h.ha.ha_commands() == []
    [ctx] = seen
    assert (ctx.origin, ctx.deferred) == ("code", True)
    assert ctx.arguments == call


async def test_a_tool_outside_the_code_set_fails_with_unknown_tool(
    h: Harness,
) -> None:
    """The app enforces the code set, also for a tool that the core turns
    on: the worker is untrusted, so the library is not a boundary."""
    agent = await h.agent(
        kind="code",
        tools__self=True,
        tools__manage=True,
        tools__workspace=True,
        tools__sandbox=True,
        tools__skill=True,
    )
    calls = _calls(h, agent)
    others = sorted({t.name for t in ALL_TOOLS} - CODE_TOOL_NAMES)
    assert {"self.create", "self.fork", "manage.update_agent", "sandbox.run"} <= set(
        others
    )
    for name in others:
        h.reset()
        result = await calls.run(name, {})
        assert result.error_code == "unknown_tool", name
        assert h.store_calls() == [], name
        assert h.ha.ha_commands() == [], name
    entries = await h.audit.entries(agent.id, limit=1000)
    assert {e.tool for e in entries} == set(others)
    assert {(e.decision, e.origin, e.invocation_id) for e in entries} == {
        ("denied", "code", "inv-code")
    }


async def test_the_llm_tools_are_off_for_pipeline_agents(h: Harness) -> None:
    agent = await h.agent(tools__self=True)
    names = {spec.name for spec in h.executor.tools_for(agent.definition)}
    assert "self.ask_model" in names
    assert not names & {"llm.ask", "llm.decide"}
    result = await h.call(agent, "llm.ask", {"model": STRONG, "question": "q"})
    assert result.error_code == "tool_off"
    assert h.models.calls == []


# ------------------------------------------------------------ identity


async def test_the_identity_comes_from_the_channel_not_the_arguments(
    h: Harness,
) -> None:
    """No code tool takes an agent ID or an invocation ID as an argument."""
    agent = await h.agent(
        kind="code",
        tools__self=True,
        tools__peer=True,
        tools__ha={"level": "admin"},
    )
    calls = _calls(h, agent)
    for name in sorted(CODE_TOOL_NAMES):
        for key in ("agent_id", "invocation_id"):
            h.reset()
            result = await calls.run(name, {key: "other"})
            assert result.error_code == "invalid_arguments", (name, key)
            assert h.store_calls() == []
    assert {e.invocation_id for e in await h.audit.entries(agent.id, 1000)} == {
        "inv-code"
    }


# ------------------------------------------------------------ approval


APPROVED_LIGHT = {
    "tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}},
    "approval__services": ["light.turn_on"],
}
TURN_ON = {
    "domain": "light",
    "service": "turn_on",
    "target": {"entity_id": "light.kitchen"},
}


async def test_a_call_that_needs_approval_fails_and_never_reaches_the_gate(
    h: Harness, gate: SpyGate
) -> None:
    agent = await h.agent(kind="code", **APPROVED_LIGHT)
    h.reset()
    result = await _calls(h, agent).run("ha.call_service", TURN_ON)
    assert result.error_code == "approval_required"
    assert gate.requests == []
    assert h.ha.ha_commands() == []
    [entry] = await h.audit.entries(agent.id)
    assert (entry.reason_code, entry.origin, entry.invocation_id) == (
        "approval_required",
        "code",
        "inv-code",
    )
    # The control: the same call from a turn goes to the gate.
    turn = await h.call(agent, "ha.call_service", TURN_ON)
    assert turn.ok, turn.error
    assert gate.requests == [(agent.id, "ha.call_service")]


@pytest.mark.parametrize(
    ("tool", "ref"),
    [
        ("llm.ask", "self"),
        ("llm.ask", "self.*"),
        ("llm.ask", "self.ask_model"),
        ("llm.decide", "self"),
        ("llm.decide", "self.*"),
        ("llm.decide", "self.decide"),
    ],
)
async def test_the_llm_tools_meet_the_approval_rules_of_the_self_tools(
    h: Harness, gate: SpyGate, tool: str, ref: str
) -> None:
    """The executor with the gate: the origin alone keeps the call from it.
    A definition names approval refs of known groups that are on only, so
    the refs are the ones of the self tools, with tools.self on."""
    agent = await h.agent(
        kind="code",
        tools__self=True,
        guardrails__models=[STRONG, DECIDER],
        approval__tools=[ref],
    )
    args = (
        {"model": STRONG, "question": "q"}
        if tool == "llm.ask"
        else {"model": DECIDER, "values": {}, "questions": DECIDE_ACTION["questions"]}
    )
    ctx = ToolContext(agent, invocation_id="inv-a", origin="code")
    result = await h.executor.execute(ctx, tool, args)
    assert result.error_code == "approval_required", (ref, result.error)
    assert gate.requests == []
    assert h.models.calls == []


# ------------------------------------------------------------ limits and audit


async def test_the_audit_log_records_each_call_from_code_also_a_read(
    h: Harness,
) -> None:
    agent = await h.agent(
        kind="code", tools__ha={"level": "read", "scope": {"areas": ["kitchen"]}}
    )
    result = await _calls(h, agent, "inv-read").run(
        "ha.get_state", {"entity_id": "light.kitchen"}
    )
    assert result.ok, result.error
    [entry] = await h.audit.entries(agent.id)
    assert (entry.tool, entry.decision, entry.status) == (
        "ha.get_state",
        "allowed",
        "ok",
    )
    assert (entry.origin, entry.invocation_id) == ("code", "inv-read")
    # A read from a turn has no audit row, as before.
    await h.call(agent, "ha.get_state", {"entity_id": "light.kitchen"})
    assert len(await h.audit.entries(agent.id)) == 1


async def test_the_tool_call_limit_of_one_invocation(h: Harness) -> None:
    agent = await h.agent(kind="code", tools__peer=True, worker={"tool_calls": 2})
    calls = _calls(h, agent)
    codes = [(await calls.run("peer.list", {})).error_code for _ in range(3)]
    assert codes == [None, None, "tool_call_limit"]
    # A new invocation has its own count.
    assert (await _calls(h, agent, "inv-2").run("peer.list", {})).ok
    entries = await h.audit.entries(agent.id)
    assert [e.reason_code for e in entries if e.decision == "denied"] == [
        "tool_call_limit"
    ]


async def test_the_model_call_limit_of_one_invocation(h: Harness) -> None:
    agent = await h.agent(
        kind="code",
        tools__peer=True,
        guardrails__models=[STRONG],
        worker={"model_calls": 2},
    )
    calls = _calls(h, agent)
    ask = {"model": STRONG, "question": "Is it cold?"}
    codes = [(await calls.run("llm.ask", ask)).error_code for _ in range(3)]
    assert codes == [None, None, "model_call_limit"]
    assert len(h.models.calls) == 2
    # Other tools still run.
    assert (await calls.run("peer.list", {})).ok


async def test_a_loop_past_a_limit_writes_one_audit_row_per_limit(
    h: Harness,
) -> None:
    agent = await h.agent(
        kind="code",
        tools__peer=True,
        guardrails__models=[STRONG],
        worker={"tool_calls": 30, "model_calls": 1},
    )
    calls = _calls(h, agent)
    ask = {"model": STRONG, "question": "Is it cold?"}
    asks = [(await calls.run("llm.ask", ask)).error_code for _ in range(20)]
    assert asks == [None] + ["model_call_limit"] * 19
    lists = [(await calls.run("peer.list", {})).error_code for _ in range(50)]
    assert lists == [None] * 10 + ["tool_call_limit"] * 40
    entries = await h.audit.entries(agent.id)
    assert sorted(str(e.reason_code) for e in entries if e.decision == "denied") == [
        "model_call_limit",
        "tool_call_limit",
    ]
    # A new invocation writes its own row again.
    other = _calls(h, agent, "inv-2")
    other.tool_calls = 30
    assert (await other.run("peer.list", {})).error_code == "tool_call_limit"
    denied = [e for e in await h.audit.entries(agent.id) if e.decision == "denied"]
    assert len(denied) == 3


async def test_the_audit_log_writes_a_non_finite_number_as_null(
    h: Harness,
) -> None:
    """The second line after the channel: a value from another path (for
    example the arguments of a model tool call) never puts NaN in a row."""
    agent = await h.agent(kind="code", tools__peer=True)
    call = AuditCall(
        agent_id=agent.id,
        agent_version=agent.version,
        invocation_id="inv-nan",
        tool="no.such_tool",
        level="unknown",
        request={"x": float("nan"), "y": [float("inf"), 1.5]},
        origin="code",
    )
    await h.audit.denied(call, "unknown_tool", "no such tool")
    [entry] = await h.audit.entries(agent.id)
    assert entry.request == {"x": None, "y": [None, 1.5]}


async def test_without_the_tools_component_each_call_is_unavailable(
    h: Harness,
) -> None:
    agent = await h.agent(kind="code", tools__peer=True)
    result = await CodeCalls(None, agent, "inv-x", "event").run("peer.list", {})
    assert result.error_code == "unavailable"


# ------------------------------------------------------------ flag off


async def test_with_code_agents_off_no_call_reaches_the_executor(
    hr: tuple[Harness, Rig],
) -> None:
    h, rig = hr
    agent = await rig.add_agent()
    rig.handler(agent, code("def handle(inv):\n    return None"))
    rig.flag[0] = False
    outcome = await rig.invoke(agent)
    assert not outcome.ok
    assert outcome.record.limit_name == "code_agents_off"
    assert rig.runtime.worker(agent.id) is None
    assert await h.audit.entries(agent.id) == []


async def test_a_pipeline_call_keeps_its_audit_and_approval_path(
    h: Harness, gate: SpyGate
) -> None:
    """The executor path of a turn is the same as before: the gate gets the
    call, and the audit row has no origin."""
    agent = await h.agent(**APPROVED_LIGHT)
    result = await h.call(agent, "ha.call_service", TURN_ON)
    assert result.ok, result.error
    assert gate.requests == [(agent.id, "ha.call_service")]
    [entry] = await h.audit.entries(agent.id)
    assert entry.origin is None
    assert entry.decision == "allowed"


# ------------------------------------------------------------ real workers


async def test_python_calls_a_tool_through_the_channel(
    hr: tuple[Harness, Rig],
) -> None:
    h, rig = hr
    agent = await rig.add_agent(
        tools={"ha": {"level": "read", "scope": {"areas": ["kitchen"]}}}
    )
    rig.handler(
        agent,
        code("""
from hagent import ToolError, ha
def handle(inv):
    state = ha.get_state(entity_id="light.kitchen")
    try:
        ha.get_state(entity_id="lock.front")
    except ToolError as err:
        denied = err.code
    return {"log": {"state": state["state"], "denied": denied}}
"""),
    )
    outcome = await rig.invoke(agent, "inv-py")
    assert outcome.ok, outcome.record
    assert outcome.record.log == {"state": "off", "denied": "out_of_scope"}
    entries = await h.audit.entries(agent.id)
    assert [(e.tool, e.decision, e.origin, e.invocation_id) for e in entries] == [
        ("ha.get_state", "denied", "code", "inv-py"),
        ("ha.get_state", "allowed", "code", "inv-py"),
    ]
    assert h.ha.ha_commands() == []


async def test_python_gets_approval_required_and_nothing_reaches_ha_or_the_gate(
    hr: tuple[Harness, Rig], gate: SpyGate
) -> None:
    h, rig = hr
    agent = await rig.add_agent(
        tools={"ha": {"level": "control", "scope": {"areas": ["kitchen"]}}},
        approval={"services": ["light.turn_on"]},
    )
    rig.handler(
        agent,
        code("""
from hagent import ToolError, ha
def handle(inv):
    try:
        ha.call_service(
            domain="light", service="turn_on", target={"entity_id": "light.kitchen"}
        )
    except ToolError as err:
        return {"log": err.code}
    return {"log": "called"}
"""),
    )
    h.reset()
    outcome = await rig.invoke(agent, "inv-approval")
    assert outcome.ok, outcome.record
    assert outcome.record.log == "approval_required"
    assert gate.requests == []
    assert h.ha.ha_commands() == []
    [entry] = await h.audit.entries(agent.id)
    assert (entry.reason_code, entry.origin, entry.invocation_id) == (
        "approval_required",
        "code",
        "inv-approval",
    )


# Code that writes raw frames to the channel, as hostile code can.
_RAW = """
import json, os, struct, sys, threading, time

def _fd():
    return int(sys.argv[sys.argv.index("--channel") + 1].split(",")[0])

def _call(fd, seq, tool="peer.list", args="{}"):
    body = ('{"type": "call", "seq": %d, "tool": "%s", "args": %s}'
            % (seq, tool, args)).encode()
    os.write(fd, struct.pack(">I", len(body)) + body)
"""


async def _stopped(worker: Any, seconds: float = 10.0) -> list[int]:
    """Wait for the stop of ``worker``. Return the write buffer sizes."""
    sizes: list[int] = []
    async with asyncio.timeout(seconds):
        while worker.stop_reason is None:
            write = worker._write
            if write is not None and not write.is_closing():
                sizes.append(write.get_write_buffer_size())
            await asyncio.sleep(0.01)
    return sizes


async def test_a_call_from_a_thread_after_the_return_gets_no_invocation(
    hr: tuple[Harness, Rig],
) -> None:
    """The library refuses a late call itself: the worker goes on, and the
    call never reaches the executor."""
    h, rig = hr
    agent = await rig.add_agent(tools={"peer": True})
    rig.handler(
        agent,
        code("""
import threading, time
from hagent import ToolError, peer

def _late():
    time.sleep(0.3)
    try:
        peer.list()
        code = None
    except ToolError as err:
        code = err.code
    with open("late.txt", "w") as handle:
        handle.write(str(code))

def handle(inv):
    if inv["data"].get("step") == "start":
        threading.Thread(target=_late).start()
        return None
    with open("late.txt") as handle:
        return {"log": handle.read()}
"""),
    )
    assert (await rig.invoke(agent, "inv-a", data={"step": "start"})).ok
    await asyncio.sleep(1.0)
    worker = rig.runtime.worker(agent.id)
    assert worker is not None
    outcome = await rig.invoke(agent, "inv-b", data={"step": "read"})
    assert outcome.ok, outcome.record
    assert outcome.record.log == "no_invocation"
    assert rig.runtime.worker(agent.id) is worker
    assert await h.audit.entries(agent.id) == []


async def test_a_raw_call_flood_between_invocations_stops_the_worker(
    hr: tuple[Harness, Rig],
) -> None:
    """The main loop of the worker never reads again (a blocked ``_recv``),
    and a thread floods call frames. The first frame stops the worker
    (``protocol``): no reply piles up in the app, and nothing reaches the
    executor."""
    h, rig = hr
    agent = await rig.add_agent(tools={"peer": True})
    rig.handler(
        agent,
        code(
            _RAW
            + """
def _flood():
    fd = _fd()
    time.sleep(0.2)
    seq = 0
    while True:
        seq += 1
        _call(fd, seq)

def handle(inv):
    sys.modules["__main__"]._recv = lambda: time.sleep(1e9)
    threading.Thread(target=_flood, daemon=True).start()
    return None
"""
        ),
    )
    assert (await rig.invoke(agent, "inv-a")).ok
    worker = rig.runtime.worker(agent.id)
    assert worker is not None
    sizes = await _stopped(worker)
    assert worker.stop_reason == "protocol"
    assert max(sizes, default=0) < 64 * 1024
    assert await h.audit.entries(agent.id) == []


async def test_replies_that_the_worker_does_not_read_stop_it(
    hr: tuple[Harness, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """In an invocation, the code sends one call frame at a time and never
    reads a reply. The pipe fills, the replies wait in the write buffer of
    the app, and above the cap the worker stops (``reply_buffer``). The
    test lowers the cap; the real cap is 2 x MAX_FRAME."""
    monkeypatch.setattr(worker_module, "WRITE_BUFFER_CAP", 4096)
    h, rig = hr
    agent = await rig.add_agent(tools={"peer": True}, worker={"tool_calls": 1})
    rig.handler(
        agent,
        code(
            _RAW
            + """
def _reply_fd():
    return int(sys.argv[sys.argv.index("--channel") + 1].split(",")[1])

def _read_reply():
    fd = _reply_fd()
    def exact(n):
        data = b""
        while len(data) < n:
            data += os.read(fd, n - len(data))
        return data
    exact(struct.unpack(">I", exact(4))[0])

def handle(inv):
    import fcntl
    # The smallest pipe (one page): few unread replies fill it, so the
    # frames can come 0.1 s apart.
    fcntl.fcntl(_reply_fd(), fcntl.F_SETPIPE_SZ, 4096)
    fd = _fd()
    for seq in range(20000):
        _call(fd, seq)
        # A frame before a reply would be a protocol stop. The first two
        # calls write audit rows: the code reads their replies, so a slow
        # host cannot make this race. Later refusals write none. The app
        # has 0.1 s for each; the code never reads their replies.
        if seq < 2:
            _read_reply()
        else:
            time.sleep(0.1)
    return None
"""
        ),
    )
    task = asyncio.create_task(rig.invoke(agent, "inv-flood"))
    worker = None
    async with asyncio.timeout(10):
        while worker is None:
            worker = rig.runtime.worker(agent.id)
            await asyncio.sleep(0.01)
    sizes = await _stopped(worker, 60.0)
    outcome = await task
    assert worker.stop_reason == "reply_buffer"
    assert not outcome.ok
    assert max(sizes, default=0) <= 4096 + 4 * 1024
    # One row for the first call and one for the limit, not one per call.
    entries = await h.audit.entries(agent.id)
    assert [e.reason_code for e in entries if e.decision == "denied"] == [
        "tool_call_limit"
    ]


async def test_a_call_frame_with_nan_stops_the_worker_and_writes_no_row(
    hr: tuple[Harness, Rig],
) -> None:
    h, rig = hr
    agent = await rig.add_agent(tools={"peer": True})
    rig.handler(
        agent,
        code(
            _RAW
            + """
def handle(inv):
    _call(_fd(), 1, "no.such_tool", '{"x": NaN}')
    time.sleep(5)
    return None
"""
        ),
    )
    outcome = await rig.invoke(agent, "inv-nan")
    assert not outcome.ok
    assert outcome.record.limit_name == "frame_invalid"
    assert await h.audit.entries(agent.id) == []


async def test_python_model_calls_meet_the_worker_limit_and_the_guard(
    hr: tuple[Harness, Rig],
) -> None:
    """The calls run in the task of the invocation: the guard that the router
    starts for the invocation is the guard of each model call."""
    h, rig = hr
    agent = await rig.add_agent(
        guardrails={"models": [STRONG]}, worker={"model_calls": 2}
    )
    rig.handler(
        agent,
        code("""
from hagent import ToolError, llm
def handle(inv):
    codes = []
    for _ in range(3):
        try:
            llm.ask(model={"provider": "openai", "model": "gpt-strong"},
                    question="Is it cold?")
            codes.append(None)
        except ToolError as err:
            codes.append(err.code)
    return {"log": codes}
"""),
    )
    seen: list[InvocationGuard | None] = []
    inner = h.models.ask

    async def ask(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seen.append(current_guard.get())
        return await inner(*args, **kwargs)

    h.models.ask = ask  # type: ignore[method-assign]
    fresh = await rig.agent(agent.id)

    async def invocation() -> tuple[Any, InvocationGuard]:
        guard = start_invocation(fresh.id, fresh.definition)
        return await rig.invoke(agent, "inv-llm"), guard

    outcome, guard = await asyncio.create_task(invocation())
    assert outcome.ok, outcome.record
    assert outcome.record.log == [None, None, "model_call_limit"]
    assert seen == [guard, guard]


async def test_an_out_of_scope_write_from_python_never_reaches_ha(
    hr: tuple[Harness, Rig],
) -> None:
    h, rig = hr
    agent = await rig.add_agent(
        tools={"ha": {"level": "control", "scope": {"areas": ["kitchen"]}}}
    )
    rig.handler(
        agent,
        code("""
from hagent import ToolError, ha
def handle(inv):
    try:
        ha.call_service(
            domain="lock", service="unlock", target={"entity_id": "lock.front"}
        )
    except ToolError as err:
        return {"log": err.code}
    return {"log": "called"}
"""),
    )
    h.reset()
    outcome = await rig.invoke(agent, "inv-lock")
    assert outcome.ok, outcome.record
    assert outcome.record.log == "out_of_scope"
    assert h.ha.ha_commands() == []


async def test_the_sandbox_environment_holds_no_secret(
    hr: tuple[Harness, Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker sees only the variables of the sandbox. The app process
    holds an HA token, API keys, a link secret and a push secret here."""
    secrets = {
        "SUPERVISOR_TOKEN": "ha-token-secret",
        "HAGENT_HA_TOKEN": "ha-token-secret-2",
        "OPENAI_API_KEY": "sk-secret",
        "OPENROUTER_API_KEY": "or-secret",
        "HAGENT_LINK_SECRET": "link-secret",
        "HAGENT_PUSH_TOKEN": "push-secret",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    _, rig = hr
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
import os, sys
def handle(inv):
    return {"log": {"environ": dict(os.environ), "argv": " ".join(sys.argv)}}
"""),
    )
    outcome = await rig.invoke(agent, "inv-env")
    assert outcome.ok, outcome.record
    log = outcome.record.log
    assert isinstance(log, dict)
    # bwrap sets PWD for --chdir: the working directory /repo.
    assert set(log["environ"]) == set(SANDBOX_ENV) | set(WORKER_ENV) | {"PWD"}
    assert log["environ"]["PWD"] == "/repo"
    for value in secrets.values():
        for text in (log["argv"], str(log["environ"])):
            assert value not in text
    assert os.environ["SUPERVISOR_TOKEN"] == "ha-token-secret"


async def test_the_decision_tool_runs_from_python(hr: tuple[Harness, Rig]) -> None:
    h, rig = hr
    decider = {"provider": "openai", "model": "gpt-6-luna"}
    agent = await rig.add_agent(guardrails={"models": [decider]})
    questions = DECIDE_ACTION["questions"]
    rig.handler(
        agent,
        code(f"""
from hagent import llm
def handle(inv):
    return {{"log": llm.decide(model={decider!r}, values={{"t": 18}},
                              questions={questions!r})}}
"""),
    )
    outcome = await rig.invoke(agent, "inv-decide")
    assert outcome.ok, outcome.record
    assert isinstance(outcome.record.log, dict)
    assert outcome.record.log["model"] == "openai/gpt-6-luna"
    assert [c[0] for c in h.models.calls] == ["decide"]


TEMPLATE_ENV = os.environ.get("HAGENT_TEMPLATE_ENV")


@pytest.mark.skipif(
    not TEMPLATE_ENV,
    reason="set HAGENT_TEMPLATE_ENV to a build of the base template",
)
async def test_the_base_template_ships_the_client_library(
    hr: tuple[Harness, Rig],
) -> None:
    """The real build of the base template (EnvBuilder, with its verify,
    compile and import check) holds the wheel of the image: the worker
    imports hagent from /env and makes a call."""
    assert TEMPLATE_ENV is not None
    h, rig = hr
    agent = await rig.add_agent(
        tools={"ha": {"level": "read", "scope": {"areas": ["kitchen"]}}}
    )
    rig.builds[agent.id] = Path(TEMPLATE_ENV)
    rig.handler(
        agent,
        code("""
import hagent
from hagent import ha
def handle(inv):
    state = ha.get_state(entity_id="light.kitchen")
    return hagent.Result(log={"file": hagent.__file__, "state": state["state"]})
"""),
    )
    outcome = await rig.invoke(agent, "inv-template")
    assert outcome.ok, outcome.record
    assert outcome.record.log == {
        "file": "/env/lib/python3.14/site-packages/hagent/__init__.py",
        "state": "off",
    }
    [entry] = await h.audit.entries(agent.id)
    assert (entry.origin, entry.invocation_id) == ("code", "inv-template")
