"""TASK-293.19: the notice in the chat when the agent program does not start.

The fake Incus gives the journal of the machine. The tests move the clock of the inbox.
"""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hagent_app.machine.allowlist import ForbiddenConfigError, check_exec
from hagent_app.machine.journal import agent_command
from hagent_app.machine.problems import MAX_LOG_CHARS, MAX_LOG_LINES, start_problem

# These names are fixtures.
from test_machine_chat import Env
from test_machine_chat import env as chat_env  # noqa: F401
from test_machine_unread import _agent, _get, _put

START = datetime(2026, 12, 30, 12, tzinfo=UTC)
ENDED = "agentd: the agent program ended after 1 s (exit code 1, 0.9 s CPU)."
SERVICE = "agentd.service: Scheduled restart job, restart counter is at 4."


def _line(text: str, seconds: float, source: str = "agent") -> dict[str, Any]:
    at = START + timedelta(seconds=seconds)
    return {"text": text, "time": at.isoformat(), "source": source}


def test_three_ends_with_no_read_are_a_problem() -> None:
    lines = [_line("Traceback:", 1), _line("ImportError: x", 1), _line(ENDED, 2)]
    assert start_problem(lines, START, None) is None
    lines += [_line("ImportError: x", 4), _line(ENDED, 5), _line("ImportError: y", 9)]
    assert start_problem(lines, START, None) is None
    lines.append(_line(ENDED, 10))
    found = start_problem(lines, START, None)
    assert found is not None
    assert (found.code, found.inbox, found.since) == (
        "agent_not_started",
        "default",
        None,
    )
    # The cause is last, with the end of the program after it.
    assert found.log[-2:] == ("ImportError: y", ENDED)
    # A read came after the first end.
    assert start_problem(lines, START + timedelta(seconds=3), START) is None


def test_the_end_of_the_service_itself_counts_too() -> None:
    """The root process does not start, or the agent has a program of its own."""
    lines = [
        entry
        for n in range(3)
        for entry in (_line("SyntaxError: x", n), _line(SERVICE, n + 0.5, "system"))
    ]
    found = start_problem(lines, START - timedelta(seconds=1), START)
    assert found is not None
    assert found.log == ("SyntaxError: x",) * 3
    # A line of the agent cannot look like one of systemd, and the other way round.
    crossed = [_line(SERVICE, n) for n in range(3)]
    crossed += [_line(ENDED, n, "system") for n in range(3)]
    assert start_problem(crossed, START - timedelta(seconds=1), START) is None


# What systemd 257 writes for a service that it cannot start, or that the kernel ends.
def _failed(at: float, *about: str) -> list[dict[str, Any]]:
    texts = [
        "Started agentd.service - The agent.",
        *(f"agentd.service: {text}" for text in about),
        "agentd.service: Consumed 1.2s CPU time, 90M memory peak.",
        SERVICE,
    ]
    return [_line(text, at, "system") for text in texts]


def test_the_cause_of_systemd_is_in_the_notice() -> None:
    """The root process does not start, so it writes no line."""
    causes = (
        "Changing to the requested working directory failed: No such file or directory",
        "Failed at step CHDIR spawning /srv/agent/.venv/bin/python: No such file",
        "Main process exited, code=exited, status=200/CHDIR",
        "Failed with result 'exit-code'.",
    )
    lines = [line for n in range(4) for line in _failed(n, *causes)]
    found = start_problem(lines, START - timedelta(seconds=1), START)
    assert found is not None
    assert found.log == tuple(f"agentd.service: {text}" for text in causes)


def test_the_lines_of_systemd_come_after_the_ones_of_the_agent() -> None:
    lines = []
    for n in range(4):
        lines += [_line(f"Work {n}-{m}", n) for m in range(5)]
        killed = "Main process exited, code=killed, status=9/KILL"
        lines += _failed(n + 0.5, killed, "Failed with result 'oom-kill'.")
    found = start_problem(lines, START - timedelta(seconds=1), START)
    assert found is not None
    assert len(found.log) == MAX_LOG_LINES + 2
    assert found.log[-3:] == (
        "Work 3-4",
        "agentd.service: Main process exited, code=killed, status=9/KILL",
        "agentd.service: Failed with result 'oom-kill'.",
    )


def test_the_log_of_the_notice_is_short() -> None:
    lines = [_line("x" * 5000, 1) for _ in range(50)]
    lines += [_line(ENDED, 2) for _ in range(3)]
    found = start_problem(lines, START, None)
    assert found is not None
    assert len(found.log) == MAX_LOG_LINES + 1
    assert {len(line) for line in found.log[:-1]} == {MAX_LOG_CHARS}


def test_the_command_is_one_of_the_fixed_ones() -> None:
    good = list(agent_command(500, 14))
    check_exec(good)
    assert good[-4:-2] == ["+", "UNIT=agentd.service"]
    for bad in (
        good[:-3],
        [*good, "+"],
        [*good, "UNIT=x"],
        [*good, "+", "_UID=0"],
        [*good[:-1], "UNIT=a b.service"],
        [*good[:-1], "MESSAGE=agentd.service"],
    ):
        with pytest.raises(ForbiddenConfigError):
            check_exec(bad)


def _journal(env: Env, *texts: str) -> None:
    """The next reads of the journal give ``texts``, written now."""
    stamp = int(env.clock().timestamp() * 1_000_000)
    lines = [
        json.dumps(
            {
                "__CURSOR": f"s=53cb;i={number:x}",
                "__REALTIME_TIMESTAMP": str(stamp),
                "PRIORITY": "6",
                "_SYSTEMD_UNIT": "agentd.service",
                "MESSAGE": text,
            }
        ).encode()
        for number, text in enumerate(texts, 1)
    ]

    async def source() -> AsyncIterator[bytes]:
        # The command gives the newest line first.
        for line in reversed(lines):
            yield line + b"\n"

    env.fake.output = lambda _command: (source(), 0)


def _codes(found: dict[str, Any]) -> list[str]:
    """The problems of the reader. The test has no model, and that is one too."""
    return [p["code"] for p in _reader(found)]


def _reader(found: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in found["problems"] if p["code"] != "model_not_callable"]


async def test_the_operator_reads_the_cause_until_the_next_read(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    await env.read(agent.id)
    # An item waits too. There is one notice for the inbox, not two.
    await _put(env, agent.id)
    env.clock.shift += timedelta(minutes=10)
    _journal(env, "ImportError: no module x", ENDED, ENDED, ENDED)
    env.clock.shift += timedelta(seconds=1)
    found = await _get(env, agent.id)
    assert _codes(found) == ["agent_not_started"]
    (problem,) = _reader(found)
    assert problem["log"] == ["ImportError: no module x", ENDED]
    assert "ended 3 times" in problem["message"]
    looks = len(env.fake.execs)
    # The UI asks each 30 s and from more than one place. The machine works once.
    await _get(env, agent.id)
    assert len(env.fake.execs) == looks

    await env.read(agent.id)
    assert _codes(await _get(env, agent.id)) == []
    env.clock.shift += timedelta(minutes=1)
    # The journal still has the lines. They are older than the read.
    assert _codes(await _get(env, agent.id)) == []


async def test_an_agent_that_reads_costs_no_look_at_the_journal(chat_env: Env) -> None:
    env = chat_env
    agent = await _agent(env)
    _journal(env, ENDED, ENDED, ENDED)
    await env.read(agent.id)
    before = len(env.fake.execs)
    assert _codes(await _get(env, agent.id)) == []
    assert len(env.fake.execs) == before


async def test_a_journal_that_does_not_answer_hides_no_other_problem(
    chat_env: Env,
) -> None:
    env = chat_env
    agent = await _agent(env)
    await env.read(agent.id)
    await _put(env, agent.id)
    env.clock.shift += timedelta(minutes=10)
    env.fake.output = None
    assert _codes(await _get(env, agent.id)) == ["inbox_not_read"]
