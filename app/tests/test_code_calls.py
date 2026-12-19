"""Tests of the calls of the client library (TASK-66.5, design-code-first 10).

The tests prove the security of a call from Python:

- each call goes through the executor of ``for_code``: the scope check of
  each code tool refuses an out-of-scope call before HA or a store sees it
  (the cases of ``test_tool_executor.py``, run with the origin ``code``);
- the agent ID and the invocation ID come from the channel only;
- ``operator.request_call`` is retired (TASK-159): each call fails with
  ``tool_removed`` and reaches nothing;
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
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.agents.service import AgentReader
from hagent_app.code import calls as calls_module
from hagent_app.code import worker as worker_module
from hagent_app.code.calls import CodeCalls
from hagent_app.code.fixed import WORKER, worker_limits_of
from hagent_app.code.worker import Worker
from hagent_app.guardrails.runtime import (
    InvocationGuard,
    current_guard,
    start_invocation,
)
from hagent_app.pipeline.tools import ALL_TOOLS
from hagent_app.sandbox.launcher import SANDBOX_ENV, WORKER_ENV
from hagent_app.tools.audit import AuditCall
from hagent_app.tools.executor import CODE_ORIGIN, CODE_TOOL_NAMES
from hagent_app.tools.radio_tools import RADIO_TOOLS
from helpers.code import Rig, make_rig
from helpers.tools import Harness, harness
from helpers.wait import WAIT_SECONDS, wait_until
from test_tool_executor import (
    CASES,
    DECIDE_ACTION,
    FILTER_TOOLS,
    GROUP_SCOPE_TOOLS,
    NOT_SCOPE_CODES,
    STRONG,
    Case,
    _agent_for,
    _resolve_args,
)

# The refusals of an output file that come after the kind check.
WORKSPACE_CODES = {"workspace_off", "output_format", "workspace_path"}
# The shared store of the path cases of a code agent (TASK-98).
SHARED_STORE = "5" * 32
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
    expected = case.code
    if "output_file" in case.args and expected in WORKSPACE_CODES:
        # A code agent has no analysis workspace (TASK-66.17): each
        # output_file is refused before the checks of the workspace.
        expected = "output_file_retired"
    definition = {**case.definition, "kind": "code"}
    args = case.args
    if args.get("store_id") == "<own>":
        # A code agent has no private store (TASK-98): the path checks run
        # on a shared store that the definition attaches with read_write.
        args = {**args, "store_id": SHARED_STORE}
        knowledge = [*definition.get("knowledge", [])]
        knowledge.append({"store_id": SHARED_STORE, "access": "read_write"})
        definition["knowledge"] = knowledge
    return Case(tool, args, expected, definition, case.setup)


CODE_CASES = [c for c in map(_code_case, CASES) if c is not None]


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        # The harness makes code agents as with the setting code_agents on.
        # The shared store of the path cases of a code agent (TASK-98).
        await value.db.run(
            lambda c: c.execute(
                "INSERT INTO knowledge_stores (id, name, agent_kind, created_at)"
                " VALUES (?, 'shared', 'code', '2026-01-01T00:00:00+00:00')",
                (SHARED_STORE,),
            )
        )
        yield value


@pytest.fixture
async def hr(tmp_path: Path) -> AsyncIterator[tuple[Harness, Rig]]:
    """The tool harness and a rig of real workers on its database."""
    (tmp_path / "h").mkdir()
    (tmp_path / "rig").mkdir()
    async with harness(tmp_path / "h") as value:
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
    # operator.ask and operator.request_call are retired: each call fails
    # (test_request_call_is_retired).
    retired = {"operator.ask", "operator.request_call"}
    pins = {"self.pin", "self.unpin", "self.list_pins"}
    # TASK-157: the providers component checks the model of llm.ask
    # (test_code_llm.py); llm.list_models reads the catalogue only.
    model_tools = {"llm.ask", "llm.list_models"}
    # TASK-254.3: the whole scope of a radio tool is its group, so
    # "tool_off" is its scope denial. Each one has a tool_off case from code.
    radio = {t for t in GROUP_SCOPE_TOOLS if t in CODE_TOOL_NAMES}
    assert CODE_TOOL_NAMES - covered == filters | retired | pins | model_tools | radio
    assert radio == {t.name for t in RADIO_TOOLS}
    assert {c.tool for c in CODE_CASES if c.code == "tool_off"} >= radio
    assert filters == {"peer.list"}


@pytest.mark.parametrize("case", CODE_CASES, ids=lambda c: f"{c.tool}-{c.code}")
async def test_an_out_of_scope_call_from_code_never_reaches_ha_or_a_store(
    h: Harness, case: Case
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
    entries = await h.audit.entries(agent.id)
    denied = [e for e in entries if e.decision == "denied"]
    assert denied[0].reason_code == case.code
    assert denied[0].tool == case.tool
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
        # TASK-254.3: with the radio group off, the executor refuses a radio
        # tool with tool_off before it checks the arguments.
        tools__radio=True,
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


# ------------------------------------------------- no approvals (TASK-159)


CONTROL_LIGHT = {
    "tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}},
}
TURN_ON = {
    "domain": "light",
    "service": "turn_on",
    "target": {"entity_id": "light.kitchen"},
}


async def test_request_call_is_retired(h: Harness) -> None:
    """TASK-159: operator.request_call fails with ``tool_removed``. The inner
    call never runs: nothing reaches HA or a store. The direct call runs."""
    agent = await h.agent(kind="code", **CONTROL_LIGHT)
    h.reset()
    calls = _calls(h, agent)
    filed = await calls.run(
        "operator.request_call", {"tool": "ha.call_service", "arguments": TURN_ON}
    )
    assert filed.error_code == "tool_removed"
    assert "call the tool directly" in (filed.error or "").lower()
    assert h.ha.ha_commands() == []
    assert h.store_calls() == []
    direct = await calls.run("ha.call_service", TURN_ON)
    assert direct.ok, direct.error
    denied, allowed = sorted(await h.audit.entries(agent.id), key=lambda e: e.id)
    assert (denied.tool, denied.reason_code) == (
        "operator.request_call",
        "tool_removed",
    )
    assert (allowed.tool, allowed.origin) == ("ha.call_service", "code")


async def test_an_old_approval_rule_no_longer_holds_a_call(h: Harness) -> None:
    """TASK-159: an old definition with approval rules still loads; the app
    drops the rules, and the call from code runs with its audit row."""
    agent = await h.agent(
        kind="code", **CONTROL_LIGHT, approval__services=["light.turn_on"]
    )
    assert "approval" not in agent.definition.to_data()
    result = await _calls(h, agent).run("ha.call_service", TURN_ON)
    assert result.ok, result.error
    [entry] = await h.audit.entries(agent.id)
    assert (entry.origin, entry.decision) == ("code", "allowed")


async def test_a_pipeline_call_keeps_its_audit_path(h: Harness) -> None:
    """The executor path of a turn is the same as before: the audit row has
    no origin."""
    agent = await h.agent(**CONTROL_LIGHT)
    result = await h.call(agent, "ha.call_service", TURN_ON)
    assert result.ok, result.error
    [entry] = await h.audit.entries(agent.id)
    assert entry.origin is None
    assert entry.decision == "allowed"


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


async def test_the_fixed_tool_call_limit_stops_a_runaway_invocation(
    h: Harness,
) -> None:
    """TASK-82.1 AC3: with no test value, the fixed internal limits apply.
    They are finite, so an invocation that loops on tool calls still
    stops."""
    agent = await h.agent(kind="code", tools__peer=True)
    assert worker_limits_of(agent.id) == WORKER
    assert WORKER.tool_calls == 100_000
    assert WORKER.model_calls == 1000
    calls = _calls(h, agent)
    # The calls before the limit: counting them one by one takes too long.
    calls.tool_calls = WORKER.tool_calls - 1
    assert (await calls.run("peer.list", {})).ok
    refused = await calls.run("peer.list", {})
    assert refused.error_code == "tool_call_limit"
    assert "100000" in (refused.error or "")


async def test_the_model_call_limit_of_one_invocation(h: Harness) -> None:
    agent = await h.agent(
        kind="code",
        tools__peer=True,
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


async def _stopped(worker: Any, seconds: float = WAIT_SECONDS) -> list[int]:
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
import os, threading, time
from hagent import ToolError, peer

def _late():
    while not os.path.exists("returned"):
        time.sleep(0.01)
    try:
        peer.list()
        code = None
    except ToolError as err:
        code = err.code
    with open("late.tmp", "w") as handle:
        handle.write(str(code))
    os.rename("late.tmp", "late.txt")

def handle(inv):
    if inv["data"].get("step") == "start":
        threading.Thread(target=_late).start()
        return None
    with open("late.txt") as handle:
        return {"log": handle.read()}
"""),
    )
    assert (await rig.invoke(agent, "inv-a", data={"step": "start"})).ok
    # The thread calls only now, so the call is late on each host.
    rig.write(agent, "returned", "")
    await wait_until((rig.tree(agent) / "late.txt").exists)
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
    while not os.path.exists("returned"):
        time.sleep(0.01)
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
    rig.write(agent, "returned", "")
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
    # The code does not read its replies, so the app tells it in a file how
    # many it wrote: one byte for each.
    rig.write(agent, "replies", "")
    replies = rig.tree(agent) / "replies"
    reply = Worker._reply

    def counted(self: Worker, seq: int, result: dict[str, Any]) -> None:
        reply(self, seq, result)
        with replies.open("a") as handle:
            handle.write(".")

    monkeypatch.setattr(Worker, "_reply", counted)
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
    # The smallest pipe (one page): few unread replies fill it.
    fcntl.fcntl(_reply_fd(), fcntl.F_SETPIPE_SZ, 4096)
    fd = _fd()
    for seq in range(20000):
        _call(fd, seq)
        # A frame before a reply would be a protocol stop, so the code waits
        # until the app wrote the reply. It reads the first two replies and
        # none of the later ones.
        if seq < 2:
            _read_reply()
        while os.path.getsize("replies") <= seq:
            time.sleep(0.002)
    return None
"""
        ),
    )
    task = asyncio.create_task(rig.invoke(agent, "inv-flood"))
    worker = None
    async with asyncio.timeout(WAIT_SECONDS):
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
    time.sleep(3600)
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
    agent = await rig.add_agent(worker={"model_calls": 2})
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


# ------------------------------------- the current definition (TASK-203)


class _ChangingReader(AgentReader):
    """The agent reader of the runtime, with a definition change before
    the read with a given number (1 is the first read)."""

    def __init__(self, h: Harness, changes: dict[int, dict[str, Any]]) -> None:
        super().__init__(h.db)
        self.h = h
        self.changes = changes
        self.reads = 0

    async def get(self, agent_id: str) -> Agent | None:
        self.reads += 1
        change = self.changes.get(self.reads)
        if change is not None:
            agent = await super().get(agent_id)
            assert agent is not None
            data = agent.definition.to_data()
            data["tools"]["ha"] = change
            await self.h.agents.update(
                agent_id, AgentDefinition.from_json(json.dumps(data))
            )
        return await super().get(agent_id)


# Worker code that calls the same service twice in one invocation.
_TWO_CALLS = """
from hagent import ToolError, ha
def handle(inv):
    out = []
    for entity_id in inv["data"]["targets"]:
        try:
            ha.call_service(
                domain="light", service="turn_on", target={"entity_id": entity_id}
            )
            out.append("ok")
        except ToolError as err:
            out.append(err.code)
    return {"log": out}
"""
KITCHEN_AND_HALL = {
    "level": "control",
    "scope": {"areas": ["kitchen"], "entities": ["light.hall"]},
}
HALL_ONLY = {"level": "control", "scope": {"entities": ["light.hall"]}}


async def test_a_narrower_scope_applies_at_the_next_call_of_a_worker(
    hr: tuple[Harness, Rig],
) -> None:
    """TASK-203: the operator narrows the HA scope between two calls of
    one worker invocation (``CodeRuntime.invoke``). The second call is out
    of scope and never reaches HA."""
    h, rig = hr
    agent = await rig.add_agent(tools={"ha": KITCHEN_AND_HALL})
    rig.handler(agent, code(_TWO_CALLS))
    rig.runtime._reader = _ChangingReader(h, {2: HALL_ONLY})
    h.reset()
    targets = ["light.kitchen", "light.kitchen"]
    outcome = await rig.invoke(agent, "inv-narrow", data={"targets": targets})
    assert outcome.ok, outcome.record
    assert outcome.record.log == ["ok", "out_of_scope"]
    assert len(h.ha.commands_of("call_service")) == 1


async def test_a_wider_scope_does_not_apply_during_a_worker_invocation(
    hr: tuple[Harness, Rig],
) -> None:
    """TASK-203 (lead decision): a wider HA scope applies at the next
    invocation. A call to the new entity during the invocation is denied
    and never reaches HA."""
    h, rig = hr
    agent = await rig.add_agent(tools={"ha": dict(CONTROL_LIGHT["tools__ha"])})
    rig.handler(agent, code(_TWO_CALLS))
    rig.runtime._reader = _ChangingReader(h, {1: KITCHEN_AND_HALL})
    h.reset()
    targets = ["light.hall", "light.kitchen"]
    outcome = await rig.invoke(agent, "inv-wide", data={"targets": targets})
    assert outcome.ok, outcome.record
    assert outcome.record.log == ["out_of_scope", "ok"]
    commands = h.ha.commands_of("call_service")
    assert len(commands) == 1
    assert "light.hall" not in str(commands)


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
    agent = await rig.add_agent()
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
