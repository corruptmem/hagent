"""Tests of the python rule action (task-38, design section 10.8).

Most tests start real bwrap sandboxes on the host runtime of
``helpers.sandbox``. They skip with the probe reason when bwrap cannot make
namespaces on the host. Tests of the availability checks and of the write
scope use the fake sandbox of ``helpers.tools``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hagent_app.inspection import queries
from hagent_app.pipeline.rules import AgentStateStores, RuleEngine, RuleStore, stage
from hagent_app.pipeline.rules.python import (
    MAX_INPUT_BYTES,
    ScriptDeclined,
    parse_output,
    rule_limits,
    rule_uid_key,
    script_input,
)
from hagent_app.pipeline.rules.spec import PythonAction, RuleSpec
from hagent_app.pipeline.stage import RuleRequest
from hagent_app.pipeline.tools import ALL_TOOLS
from hagent_app.providers.retry import RetryPolicy
from hagent_app.router import store as router_store
from hagent_app.router.models import InvocationRequest, InvocationResult
from hagent_app.sandbox import service as sandbox_service
from hagent_app.sandbox.component import SandboxComponent
from hagent_app.sandbox.service import SCRATCH_MAX_AGE_SECONDS, EffectiveLimits, Sandbox
from hagent_app.settings import SettingsComponent
from hagent_app.settings.model import SettingsPatchError, parse_patch
from hagent_app.tools import ToolContext, ToolExecutor
from helpers.sandbox import SandboxSource, probe_or_skip
from helpers.tools import harness
from helpers.wait import wait_until
from pydantic import ValidationError
from test_rules import Clock, Env, FakeDecisions, _no_sleep, rule_args

SANDBOX = {"tools__workspace": True, "tools__sandbox": True}
CONTROL_KITCHEN = {"tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}}}
FLOW = "input_number.flow"

ECHO = """
import json, sys
doc = json.load(sys.stdin)
print(json.dumps({"doc": doc, "flow": doc["data"]["temp"] * 2 + 1}))
"""


def python(script: str, **limits: int) -> dict[str, Any]:
    action: dict[str, Any] = {"type": "python", "script": script}
    if limits:
        action["limits"] = limits
    return action


async def _env(tmp_path: Path, *, real: bool) -> AsyncIterator[Env]:
    async with harness(tmp_path) as h:
        sandbox: Any = h.sandbox
        if real:
            sandbox = SandboxSource(await probe_or_skip(tmp_path / "sandbox"))
        store = RuleStore()
        store.bind(h.db)
        executor = ToolExecutor(
            replace(
                h.executor.env,
                agent_state=AgentStateStores({"rule": store}),
                sandbox=sandbox,
            ),
            h.audit,
            tools=ALL_TOOLS,
        )
        decisions = FakeDecisions()
        clock = Clock()
        engine = RuleEngine(
            store,
            h.db,
            lambda: executor,
            lambda: decisions,
            retry=RetryPolicy(attempts=2, base_delay=0),
            sleep=_no_sleep,
            monotonic=clock,
        )
        yield Env(h, store, executor, engine, decisions, clock)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    """Rules with a real bwrap sandbox."""
    async for value in _env(tmp_path, real=True):
        yield value


@pytest.fixture
async def fake(tmp_path: Path) -> AsyncIterator[Env]:
    """Rules with the fake sandbox: no process starts."""
    async for value in _env(tmp_path, real=False):
        yield value


async def _declined(env: Env, agent: Any, rule_id: str, text: str) -> None:
    outcome = await env.invoke(agent, {"temp": 20})
    assert (outcome.answered, outcome.reason) == (False, "declined"), outcome
    assert outcome.detail is not None
    assert text in outcome.detail, outcome.detail
    stats = await env.store.rule_stats(agent.id, rule_id)
    [version] = stats["versions"]
    assert (version["matched"], version["declined"], version["errors"]) == (1, 1, 0)
    assert text in version["last_decline"]
    assert version["last_decline_at"] is not None
    assert env.h.ha.commands_of("call_service") == []


# ------------------------------------------------------- AC1: the spec


def test_the_spec_accepts_a_python_action_with_limits() -> None:
    spec = RuleSpec.model_validate(
        {
            "name": "trim",
            "match": "{{ true }}",
            "action": python("print(1)", wall_seconds=5, output_kb=4),
        }
    )
    assert isinstance(spec.action, PythonAction)
    assert spec.to_data()["action"] == {
        "type": "python",
        "script": "print(1)",
        "limits": {"wall_seconds": 5, "output_kb": 4},
    }
    # The script is not a template: the template check skips it.
    assert [place for place, _ in spec.templates()] == ["match"]


@pytest.mark.parametrize(
    "action",
    [
        {"type": "python", "script": "  \n"},
        {"type": "python", "script": "print(1)", "limits": {"processes": 2}},
        {"type": "python", "script": "print(1)", "limits": {"wall_seconds": 0}},
        {"type": "python", "script": "print(1)", "extra": True},
        {"type": "python"},
    ],
)
def test_the_spec_rejects_a_bad_python_action(action: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RuleSpec.model_validate({"name": "x", "match": "{{ true }}", "action": action})


def _limits(**values: int) -> EffectiveLimits:
    base = {
        "cpu_seconds": 30,
        "wall_seconds": 60,
        "memory_mb": 1024,
        "processes": 4,
        "run_memory_mb": 4096,
        "output_kb": 32,
        "runs_per_turn": 10,
    }
    base.update(values)
    return EffectiveLimits(**base)


def test_rule_limits_only_lower_the_sandbox_limits() -> None:
    action = PythonAction.model_validate({"type": "python", "script": "x"})
    assert rule_limits(_limits(), action) == _limits(cpu_seconds=10, wall_seconds=10)
    # The sandbox limits stay a ceiling for the rule defaults too.
    assert rule_limits(_limits(wall_seconds=3), action).wall_seconds == 3
    own = PythonAction.model_validate(
        {
            "type": "python",
            "script": "x",
            "limits": {
                "wall_seconds": 600,
                "cpu_seconds": 2,
                "memory_mb": 8192,
                "output_kb": 4,
            },
        }
    )
    limits = rule_limits(_limits(), own)
    assert (limits.wall_seconds, limits.cpu_seconds) == (60, 2)
    assert (limits.memory_mb, limits.output_kb) == (1024, 4)
    low = PythonAction.model_validate(
        {"type": "python", "script": "x", "limits": {"memory_mb": 2048}}
    )
    # TASK-187: a lower memory per process no longer changes the task limit.
    assert rule_limits(_limits(memory_mb=4096), low).processes == 4


def test_the_input_document_has_a_size_cap() -> None:
    now = datetime(2026, 11, 22, 8, 0, tzinfo=UTC)
    data = script_input(
        source="invoke", inputs={"a": 1}, data={"b": 2}, context={}, now=now
    )
    assert json.loads(data) == {
        "source": "invoke",
        "inputs": {"a": 1},
        "data": {"b": 2},
        "context": {},
        "now": "2026-11-22T08:00:00+00:00",
    }
    with pytest.raises(ScriptDeclined, match="the limit is"):
        script_input(
            source="invoke",
            inputs={},
            data={"text": "x" * MAX_INPUT_BYTES},
            context={},
            now=now,
        )
    with pytest.raises(ScriptDeclined, match="no JSON form"):
        script_input(
            source="invoke", inputs={}, data={"v": float("nan")}, context={}, now=now
        )


@pytest.mark.parametrize(
    ("stdout", "text"),
    [
        ("", "not one JSON document"),
        ("NaN", "not valid JSON"),
        ('{"a": 1e999}', "not a finite number"),
        ('{"a": 1} {"b": 2}', "not one JSON document"),
        ("[" * 100_000 + "]" * 100_000, "not one JSON document"),
    ],
)
def test_output_that_is_not_one_json_document_declines(stdout: str, text: str) -> None:
    result = {"exit_code": 0, "stdout": stdout, "stderr": "", "limit": None}
    with pytest.raises(ScriptDeclined, match=text):
        parse_output(result)


# ------------------------------------------- AC2: input, output and writes


async def test_a_python_rule_answers_from_the_script_output(env: Env) -> None:
    agent = await env.agent(**SANDBOX, **CONTROL_KITCHEN, outputs=[FLOW])
    rule_id = await env.rule(
        agent,
        action=python(ECHO),
        result="{{ output.flow }}",
        writes=[
            {
                "service": "input_number.set_value",
                "entity_id": FLOW,
                "data": {"value": "{{ result }}"},
            }
        ],
    )
    env.h.reset()
    before = datetime.now(UTC)
    outcome = await env.invoke(agent, {"temp": 20}, inputs={"sensor.x": "7"})
    assert outcome.answered, outcome
    assert outcome.result == 41
    [command] = env.h.ha.commands_of("call_service")
    assert command["service_data"] == {"value": 41}
    assert command["target"] == {"entity_id": [FLOW]}
    stats = await env.store.rule_stats(agent.id, rule_id)
    assert stats["versions"][0]["answered"] == 1
    # The script got one JSON document on stdin. A second rule reads it back.
    await env.call(agent, "self.delete", {"kind": "rule", "item_id": rule_id})
    await env.rule(agent, action=python(ECHO))
    doc = (await env.invoke(agent, {"temp": 1}, inputs={"sensor.x": "7"})).result["doc"]
    assert doc["source"] == "invoke"
    assert doc["inputs"] == {"sensor.x": "7"}
    assert doc["data"]["temp"] == 1
    assert doc["context"] == {}
    assert datetime.fromisoformat(doc["now"]) >= before


async def test_a_script_runs_in_an_empty_scratch_folder(env: Env) -> None:
    """The script sees no workspace file, and its files do not stay."""
    agent = await env.agent(**SANDBOX)
    workspace = env.h.workspaces.for_agent(agent)  # type: ignore[union-attr]
    await workspace.write_bytes("notes.txt", b"private")
    script = """
import json, os, sys
os.makedirs("out", exist_ok=True)
open("out/x.txt", "w").write("x")
print(json.dumps({"cwd": os.getcwd(), "files": sorted(os.listdir("."))}))
"""
    await env.rule(agent, action=python(script))
    outcome = await env.invoke(agent)
    assert outcome.answered, outcome
    assert outcome.result == {"cwd": "/workspace", "files": ["out"]}
    assert await workspace.read_all("notes.txt", 100) == b"private"
    assert env.h.workspace_files() == [f"{agent.id}/notes.txt"]
    source = env.executor.env.sandbox
    assert isinstance(source, SandboxSource)
    assert list(source.sandbox.scratch_root.iterdir()) == []


async def test_output_feeds_writes_that_are_checked_again(fake: Env) -> None:
    """A script output that names an entity outside the scope never reaches HA."""
    agent = await fake.agent(**SANDBOX, **CONTROL_KITCHEN)
    await fake.rule(
        agent,
        action=python("print('x')"),
        writes=[
            {
                "service": "light.turn_on",
                "entity_id": "light.kitchen",
                "data": {"transition": "{{ output.target }}"},
            }
        ],
    )
    fake.h.sandbox.scratch_result = {
        "exit_code": 0,
        "stdout": json.dumps({"target": "lock.front"}),
        "stderr": "",
        "limit": None,
    }
    fake.h.reset()
    outcome = await fake.invoke(agent)
    assert outcome.reason == "rule_error"
    assert fake.h.ha.commands_of("call_service") == []
    # Review S4 (TASK-187): a rule run has its own outer UID, so it never
    # shares the process limit of a workspace run of the agent.
    assert fake.h.sandbox.uid_keys[-1] == rule_uid_key(agent.id)
    entry = (await fake.h.audit.entries(agent.id))[0]
    assert entry.decision == "denied"
    assert entry.reason_code == "out_of_scope"


# ---------------------------------------------------- AC3: failure modes


@pytest.mark.parametrize(
    ("script", "limits", "text"),
    [
        ("while True:\n    pass\n", {"wall_seconds": 1}, "timed out"),
        ("import time\ntime.sleep(30)\n", {"wall_seconds": 1}, "timed out"),
        ("import sys\nprint('bad', file=sys.stderr)\nsys.exit(3)\n", {}, "code 3"),
        ("raise ValueError('boom')\n", {}, "ValueError: boom"),
        ("print('not json')\n", {}, "not one JSON document"),
        ("print('x' * 5000)\n", {"output_kb": 1}, "output limit"),
        ("print('NaN')\n", {}, "not valid JSON"),
    ],
)
async def test_a_failing_script_makes_the_rule_decline(
    env: Env, script: str, limits: dict[str, int], text: str
) -> None:
    agent = await env.agent(**SANDBOX, **CONTROL_KITCHEN)
    rule_id = await env.rule(
        agent,
        action=python(script, **limits),
        writes=[{"service": "light.turn_on", "entity_id": "light.kitchen"}],
    )
    env.h.reset()
    await _declined(env, agent, rule_id, text)


async def test_a_script_that_ignores_a_large_input_still_answers(env: Env) -> None:
    """The pipe writer does not block when the script never reads stdin."""
    agent = await env.agent(**SANDBOX)
    await env.rule(agent, action=python("print(1)"))
    outcome = await env.invoke(agent, {"text": "x" * 500_000})
    assert outcome.answered, outcome
    assert outcome.result == 1


async def test_a_large_input_reaches_the_script(env: Env) -> None:
    agent = await env.agent(**SANDBOX)
    script = "import json, sys\nprint(len(json.load(sys.stdin)['data']['text']))\n"
    await env.rule(agent, action=python(script))
    outcome = await env.invoke(agent, {"text": "x" * 500_000})
    assert outcome.result == 500_000


# --------------------------------------------------- AC4: availability


async def test_the_agent_cannot_create_a_python_rule_without_the_sandbox(
    fake: Env,
) -> None:
    ctx_args = rule_args(action=python("print(1)"))
    off = await fake.agent()
    result = await fake.executor.execute(
        ToolContext(off, invocation_id="inv-x"), "self.create", ctx_args
    )
    assert result.error_code == "sandbox_off"
    assert "tools.sandbox" in (result.error or "")
    on = await fake.agent(**SANDBOX)
    fake.h.sandbox.available = False
    result = await fake.executor.execute(
        ToolContext(on, invocation_id="inv-y"), "self.create", ctx_args
    )
    assert result.error_code == "sandbox_unavailable"
    assert "does not work on this system" in (result.error or "")
    assert not [c for c in fake.h.sandbox.calls if c[0] == "sandbox.run_scratch"]


async def test_a_python_rule_declines_when_the_sandbox_goes_away(fake: Env) -> None:
    agent = await fake.agent(**SANDBOX)
    rule_id = await fake.rule(agent, action=python("print(1)"))
    fake.h.sandbox.scratch_result["stdout"] = "5"
    assert (await fake.invoke(agent)).result == 5
    fake.h.sandbox.available = False
    fake.h.reset()
    outcome = await fake.invoke(agent)
    assert outcome.reason == "declined"
    assert "sandbox_unavailable" in (outcome.detail or "")
    assert fake.h.sandbox.calls == []
    # The user turns the sandbox off in the definition.
    fake.h.sandbox.available = True
    agent = await fake.edit(agent, tools={"self": True, "workspace": True})
    outcome = await fake.invoke(agent)
    assert outcome.reason == "declined"
    assert "sandbox_off" in (outcome.detail or "")
    assert fake.h.sandbox.calls == []
    stats = await fake.store.rule_stats(agent.id, rule_id)
    assert stats["versions"][0]["declined"] == 2
    assert "sandbox_off" in stats["versions"][0]["last_decline"]


async def test_left_over_scratch_folders_go_at_start(tmp_path: Path) -> None:
    sandbox = await probe_or_skip(tmp_path)
    left = sandbox.scratch_root / ("a" * 32 + "-old")
    (left / "sub").mkdir(parents=True)
    (left / "sub" / "f.txt").write_text("x")
    (left / "link").symlink_to(tmp_path)
    assert sandbox.clear_scratch() == 1
    assert list(sandbox.scratch_root.iterdir()) == []
    # The symlink target stays: the removal follows no symlink.
    assert (tmp_path / "rootfs").is_dir()


# ------------------------------------------------- review fixes (task-38)


def test_n5_the_input_document_accepts_only_known_types() -> None:
    now = datetime(2026, 11, 22, 8, 0, tzinfo=UTC)
    data = script_input(
        source="invoke",
        inputs={},
        data={"at": now, "day": date(2026, 11, 22), "price": Decimal("0.25")},
        context={},
        now=now,
    )
    assert json.loads(data)["data"] == {
        "at": "2026-11-22T08:00:00+00:00",
        "day": "2026-11-22",
        "price": 0.25,
    }
    for value in (object(), {1, 2}, b"raw", Decimal("NaN")):
        with pytest.raises(ScriptDeclined, match="no JSON form"):
            script_input(
                source="invoke", inputs={}, data={"v": value}, context={}, now=now
            )


async def test_n3_an_unexpected_error_stores_a_generic_text(
    fake: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(*_args: Any) -> Any:
        msg = "secret detail of the failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(stage, "run_script", broken)
    agent = await fake.agent(**SANDBOX)
    rule_id = await fake.rule(agent, action=python("print(1)"))
    outcome = await fake.invoke(agent)
    assert outcome.reason == "rule_error"
    assert outcome.detail is not None
    assert "secret detail" not in outcome.detail
    assert "internal error (RuntimeError)" in outcome.detail
    stats = await fake.store.rule_stats(agent.id, rule_id)
    assert "secret detail" not in stats["versions"][0]["last_error"]
    # The log keeps the detail.
    assert "secret detail of the failure" in caplog.text


async def test_n2_decline_reasons_are_redacted(fake: Env) -> None:
    action_id = "HAGENT_ACCEPT_" + "c" * 32
    agent = await fake.agent(**SANDBOX)
    rule_id = await fake.rule(agent, action=python("print(1)"))
    fake.h.sandbox.scratch_result = {
        "exit_code": 1,
        "stdout": "",
        "stderr": f"leaked {action_id}",
        "limit": None,
    }
    request = InvocationRequest(agent.id, "invoke")
    await fake.h.db.run(
        lambda c: router_store.insert(c, "inv-redact", request, status="running")
    )
    outcome = await fake.engine.try_rules(RuleRequest("inv-redact", agent, request, {}))
    assert outcome.detail is not None
    assert action_id in outcome.detail
    result = InvocationResult(
        "inv-redact",
        agent.id,
        "ok",
        path="agent_turn",
        rule_id=rule_id,
        rule_version=1,
        rule_detail=outcome.detail,
    )
    await fake.h.db.run(lambda c: router_store.finish(c, result))
    trace = await fake.h.db.run(lambda c: queries.invocation_trace(c, "inv-redact"))
    assert trace is not None
    assert action_id not in trace["invocation"]["rule_detail"]
    assert "[redacted]" in trace["invocation"]["rule_detail"]
    [item] = await fake.h.db.run(
        lambda c: queries.list_invocations(c, queries.InvocationFilter(agent.id))
    )
    assert action_id not in item["rule_detail"]
    stats = await fake.store.rule_stats(agent.id, rule_id)
    assert action_id not in stats["versions"][0]["last_decline"]


async def test_n4_scratch_runs_never_count_and_run_takes_no_count(
    tmp_path: Path,
) -> None:
    sandbox = await probe_or_skip(tmp_path)
    assert "count" not in inspect.signature(sandbox.run).parameters
    limits = _limits(processes=4)
    await sandbox.run_scratch("a" * 32, limits, "python", "print(1)")
    assert sandbox.runs_in(None) == 0


async def test_n1_scratch_runs_of_one_agent_do_not_overlap(tmp_path: Path) -> None:
    sandbox = await probe_or_skip(tmp_path)
    script = (
        "import json, time\nstart = time.time()\ntime.sleep(0.4)\n"
        "print(json.dumps([start, time.time()]))\n"
    )
    limits = _limits()
    same = await asyncio.gather(
        sandbox.run_scratch("a" * 32, limits, "python", script),
        sandbox.run_scratch("a" * 32, limits, "python", script),
    )
    (_s1, e1), (s2, _e2) = sorted(json.loads(r["stdout"]) for r in same)
    assert e1 <= s2
    # Two agents still run at the same time: a short run of agent b ends
    # while a long run of agent a still runs. No wall-clock bound: on a
    # loaded host the start of a run can take seconds. Agent b starts only
    # when the run of agent a writes its marker, so agent a holds its lock
    # first: one lock for all agents would make agent b wait for the sleep.
    long = asyncio.create_task(
        sandbox.run_scratch(
            "a" * 32,
            limits,
            "python",
            "import time\nopen('started', 'w').write('x')\ntime.sleep(50)",
        )
    )
    root = sandbox.scratch_root

    def started() -> bool:
        return root.exists() and any(
            p.name.startswith("a" * 32) and (p / "started").exists()
            for p in root.iterdir()
        )

    await wait_until(started, limit=30)
    short = await sandbox.run_scratch("b" * 32, limits, "python", script)
    assert short["exit_code"] == 0
    assert not long.done()
    long.cancel()
    with pytest.raises(asyncio.CancelledError):
        await long
    # The removal of the folder of the cancelled run runs shielded.
    await wait_until(lambda: list(root.iterdir()) == [], limit=10)


async def test_l1_a_cancelled_run_waits_and_removes_its_folder(
    tmp_path: Path,
) -> None:
    sandbox = await probe_or_skip(tmp_path)
    script = (
        "import time\nopen('started', 'w').write('x')\n"
        "while True:\n    open('f', 'a').write('x')\n    time.sleep(0.01)\n"
    )
    task = asyncio.create_task(
        sandbox.run_scratch("a" * 32, _limits(), "python", script)
    )
    root = sandbox.scratch_root

    def started() -> bool:
        return root.exists() and any((p / "started").exists() for p in root.iterdir())

    await wait_until(started, limit=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The removal runs shielded; give it its retry time.
    await wait_until(lambda: list(root.iterdir()) == [], limit=5)


def test_l1_the_timer_removes_only_old_scratch_folders(tmp_path: Path) -> None:
    sandbox = Sandbox(None, tmp_path, allow_same_uid=True)
    old = sandbox.scratch_root / ("a" * 32 + "-old")
    new = sandbox.scratch_root / ("a" * 32 + "-new")
    (old / "sub").mkdir(parents=True)
    new.mkdir()
    past = time.time() - SCRATCH_MAX_AGE_SECONDS - 60
    os.utime(old, (past, past))
    assert sandbox.clear_scratch(SCRATCH_MAX_AGE_SECONDS) == 1
    assert [p.name for p in sandbox.scratch_root.iterdir()] == [new.name]


async def test_l1_the_component_sweeps_scratch_folders_on_a_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = Sandbox(None, tmp_path, allow_same_uid=True)
    calls: list[float | None] = []

    def clear(older: float | None = None) -> int:
        calls.append(older)
        return 0

    monkeypatch.setattr(sandbox, "clear_scratch", clear)
    component = SandboxComponent()
    component.sweep_seconds = 0.01
    sweeper = asyncio.create_task(component._sweep(sandbox))
    await wait_until(lambda: len(calls) >= 2, limit=5)
    sweeper.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sweeper
    assert calls[0] == SCRATCH_MAX_AGE_SECONDS


@pytest.mark.skipif(os.geteuid() == 0, reason="root removes any folder anyway")
async def test_l2_a_locked_folder_does_not_stay_in_same_uid_mode(
    tmp_path: Path,
) -> None:
    sandbox = await probe_or_skip(tmp_path)
    script = (
        "import os\nos.makedirs('a/b/c')\nopen('a/b/c/f', 'w').write('x')\n"
        "os.chmod('a/b', 0)\nos.chmod('a', 0o100)\nprint(1)\n"
    )
    result = await sandbox.run_scratch("a" * 32, _limits(), "python", script)
    assert result["exit_code"] == 0, result
    assert list(sandbox.scratch_root.iterdir()) == []


def test_m1_the_backtest_limits_are_settings_with_bounds() -> None:
    patch = parse_patch(
        {"pipeline.rule_backtest_cases": 10, "pipeline.rule_backtest_seconds": 60}
    )
    assert patch.changes()["pipeline.rule_backtest_cases"] == 10
    for bad in (
        {"pipeline.rule_backtest_cases": 0},
        {"pipeline.rule_backtest_cases": 1001},
        {"pipeline.rule_backtest_seconds": 5},
        {"pipeline.rule_backtest_seconds": 3601},
    ):
        with pytest.raises(SettingsPatchError):
            parse_patch(bad)
    # Before start, the built-in defaults apply.
    assert SettingsComponent().harness("pipeline").rule_backtest_limits() == (50, 120)


def test_new1_unlock_does_not_follow_a_symlink(tmp_path: Path) -> None:
    """review-38 NEW-1: the unlock changes no mode through a symlink."""
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o500)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "link").symlink_to(outside)
    locked = scratch / "locked"
    locked.mkdir()
    locked.chmod(0)
    fd = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY)
    try:
        sandbox_service._unlock_entry(fd, "link", 0)
        sandbox_service._unlock_entry(fd, "locked", 0)
    finally:
        os.close(fd)
    assert outside.stat().st_mode & 0o777 == 0o500
    assert locked.stat().st_mode & 0o700 == 0o700
    outside.chmod(0o700)
