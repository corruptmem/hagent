"""The prompt cache prefix of code turns (TASK-197).

Live, the cached read of Opus 5.5 turns through OpenRouter collapsed to a
fixed early point of the history while the request size stayed the same.
The tests run turns through the production chat model on a fake provider
API (``helpers/wire.py``) and compare the request bodies:

- AC2: the requests of one turn send the same content as the request
  before them and add messages at the end only (append-only), with the
  tool calls, ``run_code``, the file tools, the plan tools, the commit
  reminder, a chat message that arrives during the turn and a new hour.
- AC3: the first request of a turn after a complete turn, inside the cache
  window, is append-only against the last request of that turn.
- A reset keeps the instructions and the turn prompt in the cached
  prefix: the notice comes after them. The reset itself changes the
  history after the turn prompt (a deliberate bust).
- Each OpenRouter request names the session of the agent and its model,
  so that OpenRouter keeps the conversation on one upstream provider, and
  a call on another model does not move it.

The deliberate changes stay out of these turns: ``prune_tool_result``,
``search_tools`` (it adds tool definitions) and a goal change between
turns. The report of TASK-197 gives their cost.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code.conversation import COMMIT_REMINDER, ConversationRunner
from hagent_app.code.wakes import Wake
from hagent_app.providers.service import session_settings
from helpers.reset_check import reset_pairing  # noqa: F401 - the check of each reset (TASK-207)
from helpers.wire import (
    OPUS,
    Step,
    WireRig,
    answer,
    append_break,
    calls,
    chat,
    first_break,
    wire_rig,
)
from test_code_files import FakeTests

T0 = datetime(2026, 12, 7, 9, 40, tzinfo=UTC)
NOTICE_START = "The conversation before this point was cleared"


@pytest.fixture
async def wr(tmp_path: Path) -> AsyncIterator[WireRig]:
    async with wire_rig(tmp_path, FakeTests(limit=1000)) as rig:
        rig.at(T0)
        yield rig


def _search(query: str) -> tuple[str, dict[str, Any]]:
    return ("search_work_log", {"query": query})


def _write(path: str, content: str) -> tuple[str, dict[str, Any]]:
    return ("write_file", {"path": path, "content": content})


def _read(path: str) -> tuple[str, dict[str, Any]]:
    return ("read_file", {"path": path})


def _edit(path: str, old: str, new: str) -> tuple[str, dict[str, Any]]:
    return ("edit_file", {"path": path, "old_text": old, "new_text": new})


def _breaks(bodies: list[dict[str, Any]], start: int, end: int) -> list[str]:
    """The breaks of each request in ``bodies[start:end]`` against the
    request before it, as text."""
    out: list[str] = []
    for n in range(max(start, 1), end):
        for check in (first_break, append_break):
            found = check(bodies[n - 1], bodies[n])
            if not found.stable:
                out.append(f"request {n} ({check.__name__}): {found}")
    return out


def _work_steps() -> list[Step]:
    """A turn of 14 requests: parallel calls, ``run_code`` with nested
    calls, the plan tools and the file tools."""
    items: list[list[tuple[str, dict[str, Any]]]] = [
        [_search("a")],
        [
            (
                "write_plan",
                {
                    "items": [
                        {"id": "s1", "content": "one", "status": "in_progress"},
                        {"id": "s2", "content": "two", "status": "pending"},
                    ]
                },
            )
        ],
        [_search("b"), _search("c")],
        [
            (
                "run_code",
                {
                    "code": "import asyncio\n"
                    "r = await asyncio.gather(knowledge__list(), knowledge__list())\n"
                    "len(r)"
                },
            )
        ],
        [("run_command", {"command": "pytest -q"})],
        [_write("src/a.py", "x = 1\n")],
        [_read("src/a.py")],
        [_edit("src/a.py", "x = 1", "x = 2")],
        [_read("src/a.py")],
        [("update_task_status", {"task_id": "s1", "status": "completed"})],
        [_write("knowledge/memory/note.md", "remember\n")],
        [_search("d")],
        [_search("e")],
    ]
    steps: list[Step] = [calls(*item, n=i) for i, item in enumerate(items, 1)]
    return [*steps, answer("done", 99)]


async def test_the_requests_of_a_turn_are_append_only(wr: WireRig) -> None:
    """AC2: each request of a busy turn repeats the request before it and
    adds at the end. The commit reminder fires and stays where it fired. A
    chat message joins the turn, and a new hour starts during it."""
    agent = await wr.agent()
    joined: list[Wake] = []

    async def inbox(_agent_id: str, _turn_id: int) -> Wake | None:
        return joined.pop() if joined else None

    wr.runner.parts.inbox = inbox

    def before(n: int) -> None:
        if n == 4:
            joined.append(chat("another message"))
        if n == 9:
            wr.at(T0 + timedelta(minutes=25))  # 10:05, a new hour

    wr.script.before = before
    outcome, start = await wr.turn(agent, _work_steps())
    assert outcome.ok, outcome.error
    bodies = wr.script.bodies
    assert len(bodies) - start == 14
    assert _breaks(bodies, start, len(bodies)) == []
    text = json.dumps(bodies[-1]["messages"])
    assert COMMIT_REMINDER in text
    assert "another message" in text
    assert "2026-12-07T10:00" in text


async def test_the_next_turn_extends_the_prefix(wr: WireRig) -> None:
    """AC3: the first request of the next turn, 50 minutes later and in a
    new hour, is append-only against the last request of the turn before
    it, so it reads the cache of that turn."""
    agent = await wr.agent()
    outcome, _ = await wr.turn(agent, _work_steps())
    assert outcome.ok, outcome.error
    last = len(wr.script.bodies) - 1
    wr.at(T0 + timedelta(minutes=50))
    outcome, start = await wr.turn(agent, [calls(_search("z"), n=200), answer("ok")])
    assert outcome.ok, outcome.error
    bodies = wr.script.bodies
    assert start == last + 1
    assert _breaks(bodies, start, len(bodies)) == []


def _notice(body: dict[str, Any]) -> str | None:
    """The text of the reset notice of a request body, or ``None``."""
    return next(
        (json.dumps(m) for m in body["messages"] if NOTICE_START in json.dumps(m)),
        None,
    )


async def test_a_reset_keeps_the_instructions_before_the_notice(
    wr: WireRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The automatic reset puts its notice after the turn prompt, so the
    instructions stay the start of the system prompt and the turn prompt
    stays in the cached prefix. After the reset the requests are
    append-only again, also in the next turn."""
    monkeypatch.setattr(ConversationRunner, "_limit", lambda *_a: 24_000)
    monkeypatch.setattr(ConversationRunner, "_ceiling", lambda *_a: None)
    agent = await wr.agent()
    big = [calls(("run_code", {"code": f"'{i}' * 7000"}), n=i) for i in range(1, 10)]
    outcome, start = await wr.turn(agent, [*big, answer("done", 10)])
    assert outcome.ok, outcome.error
    bodies = wr.script.bodies
    resets = [
        n
        for n in range(start + 1, len(bodies))
        if _notice(bodies[n]) is not None
        and _notice(bodies[n]) != _notice(bodies[n - 1])
    ]
    assert resets
    reset = resets[0]
    messages = bodies[reset]["messages"]
    roles = [m["role"] for m in messages]
    prompt = roles.index("user")
    notice = next(i for i, m in enumerate(messages) if NOTICE_START in json.dumps(m))
    # The instructions come first, then the turn prompt, then the notice.
    assert "system" not in roles[prompt:notice]
    assert all(role == "system" for role in roles[:prompt])
    assert prompt < notice
    assert "### chat" in json.dumps(messages[prompt])
    # The reset changes the history only after the turn prompt.
    found = first_break(bodies[reset - 1], bodies[reset])
    assert found.where == "message"
    assert found.index is not None and found.index > prompt
    # The requests after each reset are append-only.
    after = [n for n in range(reset + 1, len(bodies)) if n not in resets]
    for n in after:
        assert append_break(bodies[n - 1], bodies[n]).stable, n
    outcome, start = await wr.turn(
        agent, [calls(("search_work_log", {"query": "q"}), n=50), answer("ok")]
    )
    assert outcome.ok, outcome.error
    assert _breaks(wr.script.bodies, start, len(wr.script.bodies)) == []


async def test_each_openrouter_request_names_the_session(wr: WireRig) -> None:
    """Each request of the chat model and of the side jobs on OpenRouter
    names the session of the agent and of the model of the request
    (OpenRouter sticky routing)."""
    agent = await wr.agent()
    outcome, _ = await wr.turn(agent, [answer("done")])
    assert outcome.ok, outcome.error
    for body in [*wr.script.bodies, *wr.script.side]:
        assert body["session_id"] == f"hagent-{agent.id}-{body['model']}"


async def test_each_anthropic_request_goes_to_anthropic_only(wr: WireRig) -> None:
    """TASK-198: each request of an ``anthropic/*`` model on OpenRouter,
    of the chat model and of the side jobs, asks for the first-party
    Anthropic upstream with no fallback."""
    agent = await wr.agent()
    outcome, _ = await wr.turn(agent, [answer("done")])
    assert outcome.ok, outcome.error
    bodies = [*wr.script.bodies, *wr.script.side]
    assert bodies
    for body in bodies:
        if body["model"].startswith("anthropic/"):
            assert body["provider"] == {
                "order": ["anthropic"],
                "allow_fallbacks": False,
            }
        else:
            assert "provider" not in body


def test_only_openrouter_gets_a_session() -> None:
    assert session_settings("openrouter", "a1", OPUS) == {
        "extra_body": {"session_id": f"hagent-a1-{OPUS}"}
    }
    assert session_settings("openai", "a1", OPUS) == {}
    assert session_settings("openrouter", None, OPUS) == {}


def test_each_model_of_an_agent_gets_its_own_session() -> None:
    """Review S2: a judge or a helper on another model does not share the
    session of the chat model, so it cannot pin the chat model to the
    upstream that served it."""
    sonnet = "anthropic/claude-sonnet-5.5"
    chat = session_settings("openrouter", "a1", OPUS)["extra_body"]["session_id"]
    other = session_settings("openrouter", "a1", sonnet)["extra_body"]["session_id"]
    assert chat != other
    assert len(chat) <= 256 and len(other) <= 256
