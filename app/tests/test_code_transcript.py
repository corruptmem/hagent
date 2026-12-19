"""Tests of the conversation transcript of code agents (TASK-72).

The tests prove the acceptance criteria of the back end:

- AC1: the route shows only conversation turns (``code_turns``), each with
  its wake sources: a chat message, a failure with its invocation IDs, an
  attention request, a schedule, a request decision and the agent.toml
  update entries.
- AC2: each turn shows the prompt, thinking, each tool call with its
  arguments and result, background tasks, compaction markers and the
  final text. Long texts are cut, and the part route gives them in full.
- AC3: a running turn shows the tool calls that started and did not end.

They also cover the refusals (flag off, pipeline agent, unknown agent or
turn), paging, a turn with no run in the tree and the redaction of secrets.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.models import Agent
from hagent_app.code import records, wake_store
from hagent_app.code.conversation import COMMIT_REMINDER_TEXT
from hagent_app.code.declarations import APPLIED
from hagent_app.code.history import (
    conversation_id,
    history_store,
    start_conversation,
)
from hagent_app.code.transcript import (
    MAX_BRIEF_CHARS,
    MAX_PART_CHARS,
    RESULT_END_CHARS,
    SUMMARY_TIME,
    TranscriptApi,
    add_running,
    build_parts,
    listed,
    main_model,
    turn_messages,
    wake_sources,
)
from hagent_app.code.wakes import Failure, Wake, WarningEntry
from hagent_app.envs.service import CLIENT_LINE
from hagent_app.http import HttpServer
from hagent_app.pins import store as pin_store
from hagent_app.repos import brain
from pydantic_ai import Tool
from pydantic_ai.capabilities import Toolset
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai_harness._background_completion import make_background_result
from pydantic_ai_harness.step_persistence import (
    ContinuableSnapshot,
    RunRecord,
    StepEvent,
)
from test_code_conversation import (
    CONTROL_KITCHEN,
    GOAL_CAPABILITIES,
    Rig,
    _applied,
    _chat,
    _client_updated,
    _text,
    _tool_returns,
    _write_goal,
    rig,
)

__all__ = ["rig"]

SECRET = "sk-test-SECRET-VALUE-123"
BIG = "x" * (MAX_PART_CHARS * 3)


# ------------------------------------------------------------ the parts


def _req(*parts: Any, run: str | None = "r2") -> ModelRequest:
    return ModelRequest(parts=list(parts), run_id=run)


def _resp(*parts: Any, run: str | None = "r2") -> ModelResponse:
    return ModelResponse(parts=list(parts), run_id=run)


def test_the_parts_keep_the_order_and_pair_each_result_with_its_call() -> None:
    messages: list[ModelMessage] = [
        _req(UserPromptPart("## Wake reasons\nchat")),
        _resp(
            ThinkingPart("I check the light."),
            ThinkingPart("", signature="opaque"),
            ToolCallPart("ha__get_state", {"entity_id": "light.a"}, tool_call_id="c1"),
        ),
        _req(ToolReturnPart("ha__get_state", '{"ok": true}', tool_call_id="c1")),
        _resp(ToolCallPart("delegate_task", {"task": "look"}, tool_call_id="c2")),
        _req(
            ToolReturnPart("delegate_task", "no", tool_call_id="c2", outcome="failed")
        ),
        _resp(TextPart("The light is **on**.")),
    ]
    parts = build_parts(messages)
    assert [p["kind"] for p in parts] == [
        "prompt",
        "thinking",
        "thinking",
        "tool_call",
        "tool_call",
        "text",
    ]
    assert [p["index"] for p in parts] == list(range(6))
    assert parts[2]["hidden"] is True
    call = parts[3]
    assert call["tool"] == "ha__get_state"
    assert call["category"] == "tool"
    assert '"light.a"' in call["arguments"]
    assert call["status"] == "ok"
    assert call["result"] == '{"ok": true}'
    assert parts[4]["category"] == "sub_agent"
    assert parts[4]["status"] == "failed"
    assert parts[5]["final"] is True


def test_each_step_has_the_time_of_its_response_and_of_its_result() -> None:
    """TASK-161: a response part has ``at``, the time of its response. A
    tool call with a result has ``ended_at``, the time of the result. The
    chat shows the duration of a group of steps from them."""
    start = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    messages: list[ModelMessage] = [
        _req(UserPromptPart("chat")),
        ModelResponse(
            parts=[
                ThinkingPart("I look."),
                ToolCallPart("read_file", {"path": "a"}, tool_call_id="c1"),
                ToolCallPart("run_command", {"command": "x"}, tool_call_id="c2"),
            ],
            timestamp=start,
            run_id="r2",
        ),
        _req(
            ToolReturnPart(
                "read_file",
                "x",
                tool_call_id="c1",
                timestamp=start + timedelta(seconds=2),
            ),
            RetryPromptPart(
                "bad",
                tool_name="run_command",
                tool_call_id="c2",
                timestamp=start + timedelta(seconds=5),
            ),
        ),
        ModelResponse(
            parts=[TextPart("Done.")],
            timestamp=start + timedelta(seconds=9),
            run_id="r2",
        ),
    ]
    parts = build_parts(messages)
    assert "at" not in parts[0]
    assert parts[1]["at"] == start.isoformat()
    read, run = parts[2], parts[3]
    assert read["at"] == start.isoformat()
    assert read["ended_at"] == (start + timedelta(seconds=2)).isoformat()
    assert run["status"] == "retried"
    assert run["ended_at"] == (start + timedelta(seconds=5)).isoformat()
    assert parts[4]["at"] == (start + timedelta(seconds=9)).isoformat()


def test_each_response_part_names_its_model() -> None:
    """TASK-104: a text, thinking and a tool call carry the model name of
    their response. The turn model is the model of most parts, so a step on
    the refusal fallback model shows as another model."""
    messages: list[ModelMessage] = [
        _req(UserPromptPart("chat")),
        ModelResponse(
            parts=[
                ThinkingPart("I look."),
                ToolCallPart("read_file", {"path": "a"}, tool_call_id="c1"),
            ],
            model_name="main-model",
            run_id="r2",
        ),
        _req(ToolReturnPart("read_file", "x", tool_call_id="c1")),
        ModelResponse(
            parts=[ToolCallPart("git__diff", {}, tool_call_id="c2")],
            model_name="fallback-model",
            run_id="r2",
        ),
        _req(ToolReturnPart("git__diff", "y", tool_call_id="c2")),
        ModelResponse(parts=[TextPart("Done.")], model_name="main-model", run_id="r2"),
    ]
    parts = build_parts(messages)
    assert [p.get("model") for p in parts] == [
        None,
        "main-model",
        "main-model",
        "fallback-model",
        "main-model",
    ]
    assert main_model(parts) == "main-model"
    assert main_model([{"kind": "prompt"}]) is None
    # A tie keeps the model of the first part.
    assert main_model([{"model": "b"}, {"model": "a"}]) == "b"


def test_a_background_task_shows_its_start_and_its_result() -> None:
    running = (
        "Tool 'ha__history' is running in background (task c1). This call is pending."
    )
    messages: list[ModelMessage] = [
        _req(UserPromptPart("prompt")),
        _resp(ToolCallPart("ha__history", {}, tool_call_id="c1")),
        _req(ToolReturnPart("ha__history", running, tool_call_id="c1")),
        _resp(TextPart("I wait.")),
        _req(make_background_result("ha__history", "c1", "the history")),
        _resp(TextPart("done")),
    ]
    parts = build_parts(messages)
    call = next(p for p in parts if p["kind"] == "tool_call")
    assert call["status"] == "background"
    result = next(p for p in parts if p["kind"] == "background_result")
    assert result["tool_call_id"] == "c1"
    assert result["text"] == "the history"
    assert result["failed"] is False
    # Only the text after the last tool call is final.
    texts = [p for p in parts if p["kind"] == "text"]
    assert [t["final"] for t in texts] == [True, True]


def test_the_turn_holds_only_the_messages_of_its_model_run() -> None:
    """The snapshot holds the whole history. A compaction rebuilds older
    messages with no model run ID; they stay out. A summary that the
    compaction wrote during the turn shows as a marker."""
    start = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
    old_summary = CompactionPart(
        "older work", metadata={SUMMARY_TIME: (start - timedelta(hours=1)).isoformat()}
    )
    new_summary = CompactionPart(
        "work of this turn", metadata={SUMMARY_TIME: start.isoformat()}
    )
    messages: list[ModelMessage] = [
        _req(old_summary, run=None),
        _req(UserPromptPart("OLD_PROMPT"), run="r1"),
        _req(ToolReturnPart("t", "[tool result cleared]", tool_call_id="o"), run=None),
        _resp(TextPart("old reply"), run="r1"),
        _req(new_summary, run=None),
        _req(UserPromptPart("NEW_PROMPT")),
        _req(ToolReturnPart("t", "[tool result cleared]", tool_call_id="n"), run=None),
        _resp(TextPart("new reply")),
    ]
    kept, lost = turn_messages(messages, start)
    text = str(kept)
    assert "OLD_PROMPT" not in text
    assert "old reply" not in text
    assert "older work" not in text
    assert "work of this turn" in text
    assert "NEW_PROMPT" in text
    assert lost is False
    parts = build_parts(kept)
    assert parts[0]["kind"] == "compaction"
    assert parts[0]["source"] == "summary"


def test_a_turn_whose_start_was_compacted_says_so() -> None:
    summary = CompactionPart("the start of the turn")
    messages: list[ModelMessage] = [
        _req(UserPromptPart("OLD"), run="r1"),
        _req(summary, run="r2"),
        _resp(TextPart("done")),
    ]
    kept, lost = turn_messages(messages)
    assert lost is True
    assert [p["kind"] for p in build_parts(kept)] == ["compaction", "text"]


def test_long_texts_are_cut_in_a_list() -> None:
    parts = build_parts(
        [
            _resp(ToolCallPart("t", {"content": BIG}, tool_call_id="c1")),
            _req(ToolReturnPart("t", BIG, tool_call_id="c1")),
            _resp(TextPart(BIG)),
        ]
    )
    call, reply = listed(parts)
    assert call["arguments_cut"] is True
    assert len(call["arguments"]) == MAX_PART_CHARS
    assert call["result_cut"] is True
    assert call["result_size"] == len(BIG)
    # The final text has a larger limit.
    assert reply["text_cut"] is False
    assert reply["text"] == BIG


def test_a_cut_result_keeps_its_end() -> None:
    """TASK-185: a shell command writes its exit code at the end of its
    result, so a cut result also gives its end. A short result has none."""
    result = BIG + "\n[exit code: 2]"
    parts = build_parts(
        [
            _resp(ToolCallPart("run_command", {"command": "x"}, tool_call_id="c1")),
            _req(ToolReturnPart("run_command", result, tool_call_id="c1")),
            _resp(ToolCallPart("run_command", {"command": "y"}, tool_call_id="c2")),
            _req(ToolReturnPart("run_command", "ok", tool_call_id="c2")),
        ]
    )
    long, short = listed(parts)
    assert long["result_cut"] is True
    assert long["result_end"] == result[-RESULT_END_CHARS:]
    assert long["result_end"].endswith("[exit code: 2]")
    assert "result_end" not in short


def test_the_brief_form_cuts_the_step_texts_shorter() -> None:
    """TASK-185: the brief form cuts the prompt, thinking and tool texts at
    MAX_BRIEF_CHARS. The final text, a progress text and a note keep the
    limits of the full list: the chat shows them without a request."""
    parts = build_parts(
        [
            _req(UserPromptPart(BIG)),
            _resp(
                ThinkingPart(BIG),
                TextPart(BIG),
                ToolCallPart("t", {"content": BIG}, tool_call_id="c1"),
            ),
            _req(ToolReturnPart("t", BIG, tool_call_id="c1")),
            _resp(TextPart(BIG)),
        ]
    )
    prompt, thinking, progress, call, reply = listed(parts, brief=True)
    for part, name in ((prompt, "text"), (thinking, "text"), (call, "arguments")):
        assert len(part[name]) == MAX_BRIEF_CHARS
        assert part[f"{name}_cut"] is True
        assert part[f"{name}_size"] > MAX_BRIEF_CHARS
    assert len(call["result"]) == MAX_BRIEF_CHARS
    assert call["result_size"] == len(BIG)
    assert call["result_end"] == BIG[-RESULT_END_CHARS:]
    assert progress["final"] is False
    assert len(progress["text"]) == MAX_PART_CHARS
    assert reply["text"] == BIG
    note = listed([{"kind": "note", "index": 0, "name": "n", "text": BIG}], brief=True)
    assert len(note[0]["text"]) == MAX_PART_CHARS


def test_a_running_turn_shows_the_calls_that_did_not_end() -> None:
    parts = build_parts([_resp(ToolCallPart("ha__get_state", {}, tool_call_id="c1"))])
    events = [
        StepEvent(run_id="r", kind="tool_call_started", step_index=1,
                  tool_call_id="c1", tool_name="ha__get_state"),
        StepEvent(run_id="r", kind="tool_call_started", step_index=2,
                  tool_call_id="c2", tool_name="run_code"),
        StepEvent(run_id="r", kind="tool_call_started", step_index=2,
                  tool_call_id="c3", tool_name="x"),
        StepEvent(run_id="r", kind="tool_call_completed", step_index=2,
                  tool_call_id="c3", tool_name="x"),
    ]  # fmt: skip
    parts = add_running(parts, events)
    assert [(p["tool_call_id"], p["status"]) for p in parts] == [
        ("c1", "running"),
        ("c2", "running"),
    ]
    assert parts[1]["category"] == "code"


def test_the_wake_sources_name_each_reason() -> None:
    wake = Wake()
    wake.add_trigger({"id": "wake", "due_at": "2026-11-29T06:00:00+00:00"})
    wake.add_failure(
        Failure(
            kind="error",
            fingerprint="exception:E:src/a.py:f",
            at="2026-11-29T06:00:00+00:00",
            invocation_id="a" * 32,
            case="Traceback " + "y" * 9000,
        )
    )
    wake.add_attention("check the boiler", "2026-11-29T06:00:00+00:00", "b" * 32)
    wake.add_warning(
        WarningEntry(
            fingerprint="log:agent:WARNING:a.py:f",
            kind="log",
            source="agent",
            level="WARNING",
            file="a.py",
            function="f",
            text="slow " + "z" * 9000,
            count=4,
            first_at="2026-11-29T05:00:00+00:00",
            last_at="2026-11-29T06:00:00+00:00",
            invocation_ids=["d" * 32],
        )
    )
    wake.add_chat({"text": "hello", "invocation_id": "c" * 32, "at": "x"})
    sources = wake_sources(wake.to_data())
    kinds = [s["kind"] for s in sources]
    assert kinds == [
        "trigger",
        "error",
        "attention",
        "warning",
        "chat",
    ]
    assert sources[1]["invocation_ids"] == ["a" * 32]
    assert len(sources[1]["case"]) <= 4000
    assert sources[2]["invocation_ids"] == ["b" * 32]
    assert (sources[3]["count"], sources[3]["fingerprint"]) == (
        4,
        "log:agent:WARNING:a.py:f",
    )
    assert len(sources[3]["text"]) <= 4000
    assert sources[4]["text"] == "hello"


def test_a_commit_reminder_source_has_the_text_of_the_prompt() -> None:
    """TASK-162: the chat shows the request that the agent got."""
    wake = Wake()
    data = {"dirty_since": "2026-11-29T06:00:00+00:00", "count": 1,
            "files": [" M state/a.json"]}  # fmt: skip
    wake.add_commit_reminder(data)
    [source] = wake_sources(wake.to_data())
    assert source["kind"] == "commit_reminder"
    assert source["data"] == data
    assert source["prompt"] == COMMIT_REMINDER_TEXT


# ------------------------------------------------------------ the routes


def test_an_old_request_decision_gives_no_wake_source() -> None:
    """TASK-159: a turn stored before holds ``request_decisions`` in its
    wake. The transcript leaves it out and shows the other reasons."""
    sources = wake_sources(
        {"request_decisions": [{"request_id": "r1"}], "chat": [{"text": "hi"}]}
    )
    assert [s["kind"] for s in sources] == ["chat"]


@dataclass
class Api:
    rig: Rig
    client: TestClient[Any, Any]
    flag: dict[str, bool] = field(default_factory=lambda: {"on": True})

    async def turn(
        self, agent: Agent, wake: Wake | None = None, *, run: bool = True
    ) -> int:
        """Store a turn row, run the turn (with ``run``) and store its end."""
        wake = wake or _chat("hello")
        db = self.rig.h.db
        now = datetime.now(UTC).isoformat()
        turn_id = await db.run(lambda c: wake_store.start_turn(c, agent.id, now, wake))
        if not run:
            return turn_id
        outcome = await self.rig.runner(agent, wake, turn_id)
        end = datetime.now(UTC).isoformat()
        await db.run(
            lambda c: wake_store.end_turn(
                c,
                turn_id,
                end,
                "ok" if outcome.ok else "failed",
                reloaded=False,
                error=outcome.error,
                reply=outcome.reply,
            )
        )
        return turn_id

    async def get(self, path: str, status: int = 200) -> Any:
        resp = await self.client.get(path)
        assert resp.status == status, await resp.text()
        return await resp.json()


@pytest.fixture
async def api(rig: Rig) -> AsyncIterator[Api]:
    flag = {"on": True}
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(
        TranscriptApi(
            lambda: rig.h.db,
            lambda: rig.repos,
            lambda: None,
            lambda: flag["on"],
            lambda: [SECRET],
        ).routes()
    )
    async with TestClient(TestServer(http.make_app())) as client:
        yield Api(rig, client, flag)


async def test_a_pending_chat_message_names_the_budget_that_blocks_it(
    rig: Rig,
) -> None:
    """TASK-199: while a spent budget blocks the turn, each message of the
    pending wake names that budget. An operator message asks with its flag.
    The field goes away when the budget is free."""
    agent = await rig.agent()
    wake = Wake()
    wake.add_chat({"text": "plain", "invocation_id": "a" * 32, "at": "x"})
    wake.add_chat(
        {"text": "flagged", "invocation_id": "b" * 32, "at": "y", "operator": True}
    )
    row = wake_store.WakeRow(wake, None, None)
    now = datetime.now(UTC).isoformat()
    await rig.h.db.run(lambda c: wake_store.save(c, agent.id, row, now))
    agent_budget = {"scope": "agent", "agent_id": agent.id, "budget_usd": 1.0,
                    "spent_usd": 1.0, "needed_usd": 0.02}  # fmt: skip
    asked: list[tuple[str, bool]] = []
    spent = {"on": True}

    async def budget_wait(agent_id: str, operator: bool) -> dict[str, Any] | None:
        asked.append((agent_id, operator))
        return agent_budget if spent["on"] and not operator else None

    transcript = TranscriptApi(
        lambda: rig.h.db, lambda: rig.repos, lambda: None, lambda: True
    )
    transcript.budget_wait = lambda: budget_wait
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(transcript.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        data = await (await client.get(_path(agent))).json()
        plain, flagged = data["pending_chat"]
        assert plain["budget"] == agent_budget
        assert "budget" not in flagged
        assert sorted(asked) == [(agent.id, False), (agent.id, True)]
        spent["on"] = False
        data = await (await client.get(_path(agent))).json()
        assert all("budget" not in m for m in data["pending_chat"])


def _path(agent: Agent, rest: str = "") -> str:
    return f"/api/agents/{agent.id}/conversation{rest}"


def _big_tool(_agent: Any) -> list[Any]:
    def read_big(path: str) -> str:
        """Read a big file."""
        return "line of the file\n" * 1000

    return [Toolset(FunctionToolset([Tool(read_big)]))]


def _read_big_then_done(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    if not info.function_tools:
        return _text("summary")
    if _tool_returns(messages[-1:]):
        # The stream of the test model sends texts and tool calls only, so
        # the unit tests cover thinking.
        return _text("Read it.")
    return ModelResponse(
        parts=[ToolCallPart("read_big", {"path": "src/a.py"}, tool_call_id="c1")]
    )


async def test_the_conversation_shows_each_turn_with_its_parts(api: Api) -> None:
    rig = api.rig
    rig.runner.parts.extras.append(_big_tool)
    agent = await rig.agent(tools__ha=CONTROL_KITCHEN)
    rig.script.reply = _read_big_then_done
    first = await api.turn(agent, _chat("Read the file"))
    rig.script.reply = lambda _m, _i: _text("second reply")
    second = await api.turn(agent, _chat("Thanks"))
    data = await api.get(_path(agent))
    assert data["agent_id"] == agent.id
    assert data["running"] is False
    assert data["next_before"] is None
    assert [t["id"] for t in data["turns"]] == [first, second]
    one = data["turns"][0]
    assert one["history"] == "ok"
    assert one["status"] == "ok"
    assert one["sources"] == [
        {"kind": "chat", "text": "Read the file", "at": None, "invocation_id": None}
    ]
    kinds = [p["kind"] for p in one["parts"]]
    assert kinds[0] == "prompt"
    assert "Read the file" in one["parts"][0]["text"]
    call = next(p for p in one["parts"] if p["kind"] == "tool_call")
    assert call["tool"] == "read_big"
    assert call["status"] == "ok"
    assert call["result_cut"] is True
    assert one["parts"][-1]["kind"] == "text"
    assert one["parts"][-1]["text"] == "Read it."
    # The second turn holds none of the first.
    two = data["turns"][1]
    assert "Read the file" not in str(two["parts"])
    assert [p["kind"] for p in two["parts"]] == ["prompt", "text"]
    # The part route gives the full result.
    full = await api.get(_path(agent, f"/turns/{first}/parts/{call['index']}"))
    assert full["part"]["result_cut"] is False
    # The full result is the text that the model saw (ToolOutputLimits can
    # cut it in the history itself).
    result = full["part"]["result"]
    assert result.startswith("line of the file")
    assert len(result) == full["part"]["result_size"] == call["result_size"]
    assert len(result) > MAX_PART_CHARS
    await api.get(_path(agent, f"/turns/{first}/parts/999"), 404)
    # One turn.
    turn = await api.get(_path(agent, f"/turns/{second}"))
    assert turn["parts"][-1]["text"] == "second reply"
    assert turn["reply"] == "second reply"


async def test_a_page_in_the_brief_form_has_short_step_texts(api: Api) -> None:
    """TASK-185: ``parts=brief`` gives the short step texts and marks each
    turn. The turn and the part routes still give the texts of the full
    list and the whole text."""
    rig = api.rig
    rig.runner.parts.extras.append(_big_tool)
    agent = await rig.agent(tools__ha=CONTROL_KITCHEN)
    rig.script.reply = _read_big_then_done
    first = await api.turn(agent, _chat("Read the file"))
    full = await api.get(_path(agent))
    brief = await api.get(_path(agent, "?parts=brief"))
    assert full["turns"][0]["parts_brief"] is False
    turn = brief["turns"][0]
    assert turn["parts_brief"] is True
    assert {k: v for k, v in turn.items() if k != "parts"} == {
        k: v for k, v in full["turns"][0].items() if k not in {"parts", "parts_brief"}
    } | {"parts_brief": True}
    call = next(p for p in turn["parts"] if p["kind"] == "tool_call")
    assert len(call["result"]) == MAX_BRIEF_CHARS
    assert call["result_cut"] is True
    assert call["result_end"].endswith("line of the file\n")
    assert turn["parts"][-1]["text"] == "Read it."
    assert len(json.dumps(brief)) < len(json.dumps(full))
    one = await api.get(_path(agent, f"/turns/{first}"))
    assert one["parts_brief"] is False
    whole = await api.get(_path(agent, f"/turns/{first}/parts/{call['index']}"))
    assert whole["part"]["result_size"] == call["result_size"]
    await api.get(_path(agent, "?parts=all"), 400)


async def test_pages_go_back_from_the_newest_turn(api: Api) -> None:
    agent = await api.rig.agent()
    ids = [await api.turn(agent, _chat(f"m{n}")) for n in range(3)]
    page = await api.get(_path(agent, "?limit=2"))
    assert [t["id"] for t in page["turns"]] == ids[1:]
    assert page["next_before"] == ids[1]
    older = await api.get(_path(agent, f"?limit=2&before={ids[1]}"))
    assert [t["id"] for t in older["turns"]] == ids[:1]
    assert older["next_before"] is None
    await api.get(_path(agent, "?limit=0"), 400)
    await api.get(_path(agent, "?limit=31"), 400)
    await api.get(_path(agent, "?before=x"), 400)


async def _post(api: Api, agent: Agent, text: str, at: datetime) -> str:
    """Store a post of the agent with no turn (handler code)."""
    return await api.rig.h.db.run(
        lambda c: pin_store.add_post(
            c,
            agent.id,
            text,
            origin="code",
            turn_id=None,
            invocation_id=None,
            at=at.isoformat(),
        )
    )


async def _started(api: Api, turn_id: int) -> datetime:
    row = await api.rig.h.db.run(
        lambda c: c.execute(
            "SELECT started_at FROM code_turns WHERE id = ?", (turn_id,)
        ).fetchone()
    )
    return datetime.fromisoformat(row[0])


async def test_posts_with_no_turn_show_on_the_page_of_their_time(api: Api) -> None:
    agent = await api.rig.agent()
    # An agent with no turns shows its posts (a migrated question).
    lone = await _post(api, agent, f"Only post {SECRET}", datetime.now(UTC))
    data = await api.get(_path(agent))
    assert data["turns"] == []
    assert [(p["message_id"], p["text"]) for p in data["posts"]] == [
        (lone, "Only post [redacted]")
    ]
    ids = [await api.turn(agent, _chat(f"m{n}")) for n in range(3)]
    starts = [await _started(api, t) for t in ids]
    tick = timedelta(microseconds=1)
    early = await _post(api, agent, "before m1", starts[1] - tick)
    middle = await _post(api, agent, "after m1", starts[1] + tick)
    late = await _post(api, agent, "after m2", starts[2] + tick)
    head = await api.get(_path(agent, "?limit=2"))
    assert [t["id"] for t in head["turns"]] == ids[1:]
    assert [p["message_id"] for p in head["posts"]] == [middle, late]
    older = await api.get(_path(agent, f"?limit=2&before={ids[1]}"))
    assert [t["id"] for t in older["turns"]] == ids[:1]
    assert [p["message_id"] for p in older["posts"]] == [lone, early]
    # A post of a turn shows in its turn, not on the page.
    await api.rig.h.db.run(
        lambda c: pin_store.add_post(
            c,
            agent.id,
            "in m2",
            origin="turn",
            turn_id=ids[2],
            invocation_id=None,
            at=(starts[2] + tick).isoformat(),
        )
    )
    head = await api.get(_path(agent, "?limit=2"))
    assert [p["text"] for p in head["posts"]] == ["after m1", "after m2"]
    assert [p["text"] for p in head["turns"][-1]["posts"]] == ["in m2"]


async def test_a_turn_with_no_run_in_the_tree_keeps_its_row(api: Api) -> None:
    agent = await api.rig.agent()
    wake = Wake()
    wake.add_failure(
        Failure(
            kind="invalid_result",
            fingerprint="result:outputs.x",
            at="2026-11-29T06:00:00+00:00",
            invocation_id="d" * 32,
        )
    )
    turn_id = await api.turn(agent, wake, run=False)
    await api.rig.h.db.run(
        lambda c: wake_store.end_turn(
            c, turn_id, "2026-11-29T06:01:00+00:00", "failed",
            reloaded=False, error="history: gone",
        )
    )  # fmt: skip
    data = await api.get(_path(agent))
    turn = data["turns"][0]
    assert turn["history"] == "missing"
    assert turn["parts"] == []
    assert turn["error"] == "history: gone"
    assert turn["sources"][0]["kind"] == "invalid_result"
    assert turn["sources"][0]["invocation_ids"] == ["d" * 32]


async def test_a_running_turn_shows_its_open_tool_call(api: Api) -> None:
    rig = api.rig
    agent = await rig.agent()
    await api.turn(agent)
    turn_id = await api.turn(agent, run=False)
    store = rig.runner.store(agent.id)
    rid = f"code-{agent.id}-{turn_id}"
    await store.register_run(
        RunRecord(run_id=rid, conversation_id=conversation_id(agent.id))
    )
    await store.append_event(
        StepEvent(run_id=rid, kind="tool_call_started", step_index=1,
                  tool_call_id="c9", tool_name="ha__get_state")
    )  # fmt: skip
    data = await api.get(_path(agent))
    turn = data["turns"][-1]
    assert turn["status"] == "running"
    # No snapshot yet: the run is there, with no step.
    assert turn["history"] == "empty"
    await store.save_snapshot(
        ContinuableSnapshot(
            run_id=rid,
            step_index=1,
            state="interrupted",
            messages=[
                ModelRequest(parts=[UserPromptPart("RUNNING_PROMPT")], run_id="m9"),
                ModelResponse(
                    parts=[ToolCallPart("ha__get_state", {}, tool_call_id="c9")],
                    run_id="m9",
                ),
            ],
        )
    )
    data = await api.get(_path(agent))
    turn = data["turns"][-1]
    assert turn["history"] == "ok"
    assert "RUNNING_PROMPT" in turn["parts"][0]["text"]
    assert turn["parts"][1]["status"] == "running"
    # The start of the running call is the time of its start event.
    assert turn["parts"][1]["at"].startswith(str(datetime.now(UTC).year))


async def test_the_updates_of_agent_toml_are_a_source(api: Api) -> None:
    rig = api.rig
    agent = await rig.agent()
    await _applied(rig, agent, ["- schedule morning: created"])
    first = await api.turn(agent)
    second = await api.turn(agent)
    data = await api.get(_path(agent))
    by_id = {t["id"]: t for t in data["turns"]}
    update = by_id[first]["sources"][0]
    assert update["kind"] == "agent_toml"
    assert update["events"][0]["lines"] == ["- schedule morning: created"]
    assert all(s["kind"] != "agent_toml" for s in by_id[second]["sources"])


async def test_an_update_event_passes_its_items_and_commit(api: Api) -> None:
    """TASK-162: the items of an apply reach the source as fields. An
    event from before has only its lines (test above)."""
    rig = api.rig
    agent = await rig.agent()
    items = [{"op": "added", "kind": "trigger", "name": "wake",
              "trigger_type": "time", "detail": "cron 0 * * * *"}]  # fmt: skip
    detail = {
        "sha256": "x",
        "changes": ["- trigger added: wake (cron 0 * * * *)"],
        "items": [*items, "not an item"],
        "commit": "c0ffee",
        "dirty": False,
    }
    await rig.h.db.run(
        lambda c: records.insert_event(c, agent.id, APPLIED, "agent.toml", detail)
    )
    first = await api.turn(agent)
    data = await api.get(_path(agent))
    [event] = {t["id"]: t for t in data["turns"]}[first]["sources"][0]["events"]
    assert event["items"] == items
    assert event["commit"] == "c0ffee"
    assert event["lines"] == ["- trigger added: wake (cron 0 * * * *)"]
    assert "notes" not in event


async def test_an_update_event_with_only_notes_passes_the_notes(api: Api) -> None:
    """TASK-162: an apply with notes and no change is a source. Its event has
    no items and passes the notes."""
    rig = api.rig
    agent = await rig.agent()
    detail = {
        "sha256": "x",
        "changes": ["- The [goal] table is ignored."],
        "items": [],
        "notes": ["The [goal] table is ignored.", 3],
        "commit": "c0ffee",
        "dirty": False,
    }
    await rig.h.db.run(
        lambda c: records.insert_event(c, agent.id, APPLIED, "agent.toml", detail)
    )
    first = await api.turn(agent)
    data = await api.get(_path(agent))
    [event] = {t["id"]: t for t in data["turns"]}[first]["sources"][0]["events"]
    assert event["items"] == []
    assert event["notes"] == ["The [goal] table is ignored."]


async def test_a_new_client_wheel_is_an_app_note_source(api: Api) -> None:
    rig = api.rig
    agent = await rig.agent()
    await _client_updated(rig, agent)
    first = await api.turn(agent)
    data = await api.get(_path(agent))
    by_id = {t["id"]: t for t in data["turns"]}
    update = by_id[first]["sources"][0]
    assert update["kind"] == "agent_toml"
    [event] = update["events"]
    assert event["kind"] == "client_updated"
    assert event["lines"] == [CLIENT_LINE]


async def test_secrets_never_show(api: Api) -> None:
    agent = await api.rig.agent()
    await api.turn(agent, _chat(f"my key is {SECRET}"))
    resp = await api.client.get(_path(agent))
    text = await resp.text()
    assert SECRET not in text
    assert "[redacted]" in text


async def test_the_routes_refuse_other_agents_and_the_flag_off(api: Api) -> None:
    agent = await api.rig.agent()
    turn_id = await api.turn(agent)
    pipeline = await api.rig.h.agent(name="Machine", kind="machine")
    other = await api.rig.agent(name="Other")
    data = await api.get(_path(pipeline), 409)
    assert data["error"]["code"] == "not_code_agent"
    await api.get(f"/api/agents/{'0' * 32}/conversation", 404)
    data = await api.get(_path(other, f"/turns/{turn_id}"), 404)
    assert data["error"]["code"] == "turn_not_found"
    api.flag["on"] = False
    for path in (
        _path(agent),
        _path(agent, f"/turns/{turn_id}"),
        _path(agent, f"/turns/{turn_id}/parts/0"),
        _path(agent, "/goal"),
        _path(agent, "/plan"),
    ):
        data = await api.get(path, 409)
        assert data["error"]["code"] == "code_agents_off"


async def test_the_goal_route_shows_the_goal_and_the_milestones(api: Api) -> None:
    """AC6: the goal, its criteria, the verdicts and the milestone progress."""
    agent = await api.rig.agent()
    data = await api.get(_path(agent, "/goal"))
    assert (data["goal"], data["milestones"]) == (None, [])
    verdict = {
        "at": "t",
        "turn": 3,
        "accepted": False,
        "summary": "no evidence",
        "criteria": [{"id": "c1", "met": False, "reason": "no log"}],
    }
    _write_goal(api.rig, agent, verdicts=[verdict], idle_turns=2)
    api.rig.write(
        agent,
        ".hagent/plan.json",
        json.dumps(
            [
                {"content": "Fit the model", "status": "completed"},
                {"content": "Check a week", "status": "pending"},
            ]
        ),
    )
    data = await api.get(_path(agent, "/goal"))
    goal = data["goal"]
    assert (goal["text"], goal["status"], goal["idle_turns"]) == (
        "Keep the house warm",
        "active",
        2,
    )
    assert goal["criteria"][0]["id"] == "c1"
    assert goal["verdicts"][0]["criteria"][0]["reason"] == "no log"
    assert data["progress"] == {"total": 2, "completed": 1, "pending": 1}
    assert data["stall_turns"] == 6
    # A goal of older operator instructions shows as stale.
    _write_goal(api.rig, agent, operator="an older text")
    data = await api.get(_path(agent, "/goal"))
    assert data["goal"]["status"] == "stale"


async def test_the_goal_route_shows_the_stall_question(api: Api) -> None:
    """TASK-86: a paused goal reaches the goal route with the ID of the
    question to the operator, so the goal panel can link the request."""
    agent = await api.rig.agent(capabilities=GOAL_CAPABILITIES)
    _write_goal(
        api.rig,
        agent,
        status="escalated",
        escalation_reason="no milestone progress in 6 turns",
        escalation_request="a" * 32,
    )
    data = await api.get(_path(agent, "/goal"))
    goal = data["goal"]
    assert goal["needs_operator"] is True
    assert goal["escalation_request"] == "a" * 32
    # TASK-166: the stall reason of an old goal file shows in the words of
    # the UI.
    assert goal["escalation_reason"] == "no plan step completed in 6 turns"


_PLAN = [
    {"id": "a1", "content": "Fit the model", "status": "completed"},
    {"id": "a2", "content": "Check a week", "status": "pending"},
    {"id": "a3", "content": "Tune the curve", "status": "in_progress"},
]


async def test_the_plan_route_shows_the_steps_and_their_waits(api: Api) -> None:
    """TASK-166: the plan steps, the count of each status, and the wait
    mark of each open step from the goal file, with its turn number."""
    agent = await api.rig.agent(capabilities=GOAL_CAPABILITIES)
    data = await api.get(_path(agent, "/plan"))
    assert data == {
        "agent_id": agent.id,
        "enabled": True,
        "steps": [],
        "progress": {"total": 0, "archived": 0},
        "turn_numbers": {},
    }
    turn_id = await api.turn(agent, run=False)
    api.rig.write(agent, ".hagent/plan.json", json.dumps(_PLAN))
    wait = {"reason": "a week of readings", "at": "t", "turn": turn_id}
    _write_goal(
        api.rig,
        agent,
        waits=[
            {"milestone": "Check a week", **wait},
            # A mark of a completed step is not shown.
            {"milestone": "Fit the model", **wait},
        ],
    )
    data = await api.get(_path(agent, "/plan"))
    assert [(s["id"], s["content"], s["status"]) for s in data["steps"]] == [
        ("a1", "Fit the model", "completed"),
        ("a2", "Check a week", "pending"),
        ("a3", "Tune the curve", "in_progress"),
    ]
    assert [s["wait"] for s in data["steps"]] == [None, wait, None]
    assert data["progress"] == {
        "total": 3,
        "completed": 1,
        "pending": 1,
        "in_progress": 1,
        "archived": 0,
    }
    assert data["turn_numbers"] == {str(turn_id): 1}
    assert "archived" not in data


async def test_the_plan_route_shows_the_archived_steps_on_request(api: Api) -> None:
    """TASK-170: the plan route counts the archived plan steps. With
    ``archived=1`` it returns them, newest first, with the time and the turn
    number. A step that is in the plan again, or a second entry of one
    step, does not count twice."""
    agent = await api.rig.agent(capabilities=GOAL_CAPABILITIES)
    turn_id = await api.turn(agent, run=False)
    api.rig.write(agent, ".hagent/plan.json", json.dumps(_PLAN[1:]))
    entries: list[dict[str, Any]] = [
        {"id": "b1", "content": "Read the sensors", "status": "completed"},
        {"id": "b2", "content": "Try a rule", "status": "cancelled"},
        {"id": "b1", "content": "Read the sensors", "status": "completed"},
        # Back in the plan: not archived now.
        {"id": "a2", "content": "Check a week", "status": "completed"},
        # Restored after its archive entry.
        {"id": "b3", "content": "Fit again", "status": "completed"},
        {"id": "b3", "restored": True},
        # The ID of a plan step with other content: another step.
        {"id": "a3", "content": "Tune the old curve", "status": "completed"},
    ]
    lines = [
        json.dumps({**e, "archived_at": f"t{n}", "turn": turn_id})
        for n, e in enumerate(entries)
    ]
    api.rig.write(agent, ".hagent/plan-archive.jsonl", "\n".join(lines) + "\nbad\n")
    data = await api.get(_path(agent, "/plan"))
    assert data["progress"]["archived"] == 3
    assert "archived" not in data
    data = await api.get(_path(agent, "/plan") + "?archived=1")
    assert data["archived"] == [
        {
            "id": "a3",
            "content": "Tune the old curve",
            "status": "completed",
            "archived_at": "t6",
            "turn": turn_id,
        },
        {
            "id": "b1",
            "content": "Read the sensors",
            "status": "completed",
            "archived_at": "t2",
            "turn": turn_id,
        },
        {
            "id": "b2",
            "content": "Try a rule",
            "status": "cancelled",
            "archived_at": "t1",
            "turn": turn_id,
        },
    ]
    assert data["turn_numbers"] == {str(turn_id): 1}
    await api.get(_path(agent, "/plan") + "?archived=2", 400)


async def test_the_plan_route_works_with_the_goal_off(api: Api) -> None:
    """TASK-166: the plan exists without the goal capability. With no goal
    file no step waits. ``enabled`` follows ``capabilities.planning``."""
    agent = await api.rig.agent(
        capabilities={**GOAL_CAPABILITIES, "goal": False, "planning": True}
    )
    api.rig.write(agent, ".hagent/plan.json", json.dumps(_PLAN))
    data = await api.get(_path(agent, "/plan"))
    assert data["enabled"] is True
    assert len(data["steps"]) == 3
    assert all(s["wait"] is None for s in data["steps"])
    # The marks of an old goal file are stale with the goal off.
    wait = {"reason": "a week of readings", "at": "t", "turn": 1}
    _write_goal(api.rig, agent, waits=[{"milestone": "Check a week", **wait}])
    data = await api.get(_path(agent, "/plan"))
    assert all(s["wait"] is None for s in data["steps"])
    off = await api.rig.agent(
        name="Off", capabilities={**GOAL_CAPABILITIES, "planning": False}
    )
    data = await api.get(_path(off, "/plan"))
    assert (data["enabled"], data["steps"]) == (False, [])


async def test_the_plan_route_refuses_a_machine_agent(api: Api) -> None:
    pipeline = await api.rig.h.agent(name="Machine", kind="machine")
    data = await api.get(_path(pipeline, "/plan"), 409)
    assert data["error"]["code"] == "not_code_agent"
    await api.get(f"/api/agents/{'0' * 32}/conversation/plan", 404)


async def test_the_plan_route_reads_only_its_own_agent(api: Api) -> None:
    """TASK-166: the plan and the turn numbers of one agent never show for
    another agent."""
    rig = api.rig
    agent = await rig.agent(name="One", capabilities=GOAL_CAPABILITIES)
    other = await rig.agent(name="Two", capabilities=GOAL_CAPABILITIES)
    turn_id = await api.turn(agent, run=False)
    rig.write(agent, ".hagent/plan.json", json.dumps(_PLAN))
    _write_goal(
        rig,
        agent,
        waits=[
            {"milestone": "Check a week", "reason": "r", "at": "t", "turn": turn_id}
        ],
    )
    data = await api.get(_path(other, "/plan"))
    assert (data["steps"], data["turn_numbers"]) == ([], {})


async def test_an_agent_with_no_history_folder_shows_its_rows(api: Api) -> None:
    agent = await api.rig.agent()
    await api.turn(agent, run=False)
    data = await api.get(_path(agent))
    assert data["turns"][0]["history"] == "missing"
    assert not (api.rig.tree(agent) / ".hagent/history").exists()


async def test_a_failed_turn_never_shows_the_turn_before_it(api: Api) -> None:
    """A turn that fails before its first provider call keeps no run in the
    tree (TASK-130). The turn never shows the prompt or the reply of the
    turn before it."""
    from hagent_app.providers.errors import BudgetExceededError  # noqa: PLC0415

    rig = api.rig
    agent = await rig.agent()
    rig.script.reply = lambda _m, _i: _text("FIRST_REPLY")
    await api.turn(agent, _chat("FIRST_PROMPT"))

    def broke(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        msg = "the daily budget of the agent is used up"
        raise BudgetExceededError(msg, "agent")

    rig.script.reply = broke
    failed = await api.turn(agent, _chat("FAILED_PROMPT"))
    turn = await api.get(_path(agent, f"/turns/{failed}"))
    text = str(turn["parts"])
    assert "FIRST_PROMPT" not in text
    assert "FIRST_REPLY" not in text
    assert turn["parts"] == []
    assert turn["history"] == "missing"
    assert turn["status"] == "failed"


def test_a_provider_compaction_of_the_turn_shows_as_a_marker() -> None:
    """The provider compaction writes its part in a response with no model
    run ID, before the steps that it keeps."""
    start = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
    old = ModelResponse(
        parts=[CompactionPart("old", provider_name="test")],
        timestamp=start - timedelta(hours=1),
    )
    new = ModelResponse(
        parts=[CompactionPart("the work so far", provider_name="test")],
        timestamp=start + timedelta(seconds=5),
    )
    later = start + timedelta(seconds=6)
    messages: list[ModelMessage] = [
        old,
        new,
        ModelResponse(parts=[TextPart("kept step")], run_id="r2", timestamp=later),
    ]
    kept, lost = turn_messages(messages, start)
    parts = build_parts(kept)
    assert [p["kind"] for p in parts] == ["compaction", "text"]
    assert parts[0]["source"] == "provider"
    assert parts[0]["text"] == "the work so far"
    assert lost is True


# ------------------------------------------------------------ review fixes


async def _stored_turn(  # noqa: PLR0913 - test helper
    api: Api,
    agent: Agent,
    messages: list[ModelMessage],
    *,
    wake: Wake | None = None,
    reply: str | None = None,
    end: bool = True,
) -> int:
    """A turn row with a run and one snapshot that the test writes."""
    rig = api.rig
    turn_id = await api.turn(agent, wake, run=False)
    store = history_store(brain.ensure(rig.tree(agent)))
    rid = f"code-{agent.id}-{turn_id}"
    await store.register_run(
        RunRecord(
            run_id=rid,
            conversation_id=conversation_id(agent.id),
            started_at=datetime.now(UTC) - timedelta(seconds=5),
        )
    )
    await store.save_snapshot(
        ContinuableSnapshot(run_id=rid, step_index=1, messages=messages)
    )
    if end:
        await rig.h.db.run(
            lambda c: wake_store.end_turn(
                c, turn_id, datetime.now(UTC).isoformat(), "ok",
                reloaded=False, reply=reply,
            )
        )  # fmt: skip
    return turn_id


def _no_part_of_secret(text: str) -> None:
    assert SECRET not in text
    # Any start of the secret of 6 characters or more is a leak.
    for n in range(6, len(SECRET) + 1):
        assert SECRET[:n] not in text, SECRET[:n]


async def test_a_secret_across_a_cut_never_shows_its_start(api: Api) -> None:
    """Each text is redacted before the cut, so a cut never keeps the start
    of a secret (review S1)."""
    from hagent_app.code.transcript import (  # noqa: PLC0415
        MAX_REPLY_CHARS,
        MAX_WAKE_CHARS,
    )

    agent = await api.rig.agent()
    result = "r" * (MAX_PART_CHARS - 10) + SECRET + "r" * 100
    final = "f" * (MAX_REPLY_CHARS - 10) + SECRET
    wake = Wake()
    wake.add_failure(
        Failure(
            kind="error",
            fingerprint="exception:E:src/a.py:f",
            at="2026-11-29T06:00:00+00:00",
            invocation_id="a" * 32,
            case="c" * (MAX_WAKE_CHARS - 10) + SECRET,
        )
    )
    turn_id = await _stored_turn(
        api,
        agent,
        [
            ModelRequest(parts=[UserPromptPart("go")], run_id="m1"),
            ModelResponse(
                parts=[ToolCallPart("read", {"p": 1}, tool_call_id="c1")], run_id="m1"
            ),
            ModelRequest(
                parts=[ToolReturnPart("read", result, tool_call_id="c1")], run_id="m1"
            ),
            ModelResponse(parts=[TextPart(final)], run_id="m1"),
        ],
        wake=wake,
        reply=final,
    )
    for path in (_path(agent), _path(agent, f"/turns/{turn_id}")):
        resp = await api.client.get(path)
        text = await resp.text()
        _no_part_of_secret(text)
    data = await api.get(_path(agent, f"/turns/{turn_id}"))
    call = next(p for p in data["parts"] if p["kind"] == "tool_call")
    assert call["result_cut"] is True
    assert data["reply_cut"] is False
    full = await api.client.get(_path(agent, f"/turns/{turn_id}/parts/{call['index']}"))
    text = await full.text()
    _no_part_of_secret(text)
    assert "[redacted]" in text


async def test_a_poll_parses_only_the_running_turn(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parts of an ended turn come from the cache. The parse runs in a
    worker thread, not on the event loop (review S2)."""
    import threading  # noqa: PLC0415

    from hagent_app.code.history import LockedFileStepStore  # noqa: PLC0415

    calls: list[tuple[str, int]] = []
    real = LockedFileStepStore.latest_snapshot

    async def counted(self: LockedFileStepStore, **kwargs: Any) -> Any:
        calls.append((kwargs["run_id"], threading.get_ident()))
        return await real(self, **kwargs)

    monkeypatch.setattr(LockedFileStepStore, "latest_snapshot", counted)
    agent = await api.rig.agent()
    step: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("ENDED")], run_id="m1"),
        ModelResponse(parts=[TextPart("done")], run_id="m1"),
    ]
    ended = await _stored_turn(api, agent, step)
    # A failed turn: its snapshot holds only older messages, so it has no
    # step.
    old = datetime.now(UTC) - timedelta(hours=1)
    failed = await _stored_turn(
        api,
        agent,
        [ModelRequest(parts=[UserPromptPart("OLD")], run_id="m0", timestamp=old)],
    )
    running = await _stored_turn(
        api,
        agent,
        [
            ModelRequest(parts=[UserPromptPart("RUNNING")], run_id="m2"),
            ModelResponse(parts=[TextPart("working")], run_id="m2"),
        ],
        end=False,
    )
    first = await api.get(_path(agent))
    assert [t["history"] for t in first["turns"]] == ["ok", "empty", "ok"]
    assert first["turns"][1]["id"] == failed
    assert len(calls) == 3
    assert all(ident != threading.get_ident() for _, ident in calls)
    calls.clear()
    again = await api.get(_path(agent))
    assert again["turns"] == first["turns"]
    assert [rid.rsplit("-", 1)[1] for rid, _ in calls] == [str(running)]
    # One turn: an ended turn is in the cache too.
    calls.clear()
    await api.get(_path(agent, f"/turns/{ended}"))
    assert calls == []
    # A new snapshot of an ended turn changes its mark: the reader reads it.
    store = history_store(brain.ensure(api.rig.tree(agent)))
    await store.save_snapshot(
        ContinuableSnapshot(
            run_id=f"code-{agent.id}-{ended}",
            step_index=2,
            messages=[*step, ModelResponse(parts=[TextPart("NEW")], run_id="m1")],
        )
    )
    data = await api.get(_path(agent, f"/turns/{ended}"))
    assert data["parts"][-1]["text"] == "NEW"


def test_the_cache_keeps_its_limits() -> None:
    from hagent_app.code.transcript import PartCache, _Read  # noqa: PLC0415

    cache = PartCache(turns=2, chars=10)

    def key(n: int) -> Any:
        return ("a", f"r{n}", (n, 0, 0), ())

    def read(text: str) -> _Read:
        return _Read("ok", [{"kind": "text", "text": text}])

    cache.put(key(1), read("aaaa"))
    cache.put(key(2), read("bbbb"))
    assert cache.get(key(1)) is not None
    cache.put(key(3), read("cccc"))
    # Two turns at most: the least recently used turn (2) goes.
    assert cache.get(key(2)) is None
    assert len(cache) == 2
    # Ten characters at most.
    cache.put(key(4), read("dddddddd"))
    assert cache.get(key(4)) is not None
    assert len(cache) == 1
    # A turn with more text than the cache holds stays out of it.
    cache.put(key(5), read("e" * 11))
    assert cache.get(key(5)) is None


async def test_a_symlinked_history_folder_is_never_read(api: Api) -> None:
    agent = await api.rig.agent()
    await api.turn(agent)
    history = api.rig.tree(agent) / ".hagent/history"
    moved = history.with_name("moved")
    history.rename(moved)
    history.symlink_to(moved, target_is_directory=True)
    data = await api.get(_path(agent))
    assert data["turns"][0]["history"] == "missing"


async def test_each_turn_shows_its_cost(api: Api) -> None:
    """The cost of a turn is the sum of the provider calls of its meter ID
    (TASK-71). A turn with no provider call has no cost."""
    agent = await api.rig.agent()
    turn_id = await api.turn(agent, run=False)
    data = await api.get(_path(agent))
    assert data["turns"][0]["cost"] is None
    ident = f"code-{agent.id}-{turn_id}"
    now = datetime.now(UTC).isoformat()
    for usd, tokens in ((0.25, 100), (0.5, 300)):

        def insert(
            c: sqlite3.Connection, usd: float = usd, tokens: int = tokens
        ) -> None:
            c.execute(
                "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
                " agent_id, provider, call_type, model, status, input_tokens,"
                " output_tokens, cost_pusd, cost_source, invocation_id, purpose)"
                " VALUES (?, ?, ?, ?, 'openai', 'chat', 'm', 'ok', ?, 10, ?,"
                " 'price_table', ?, 'code_turn')",
                (now, now, now[:10], agent.id, tokens, int(usd * 10**12), ident),
            )

        await api.rig.h.db.run(insert)
    turn = await api.get(_path(agent, f"/turns/{turn_id}"))
    assert turn["cost"] == {
        "cost_usd": 0.75,
        "model_calls": 2,
        "input_tokens": 400,
        "output_tokens": 20,
    }


async def test_each_turn_lists_its_models_by_purpose(api: Api) -> None:
    """TASK-104: ``models`` lists the provider calls of the turn and of its
    cache expiry compaction by purpose and model; calls of another turn
    never show."""
    agent = await api.rig.agent()
    turn_id = await api.turn(agent, run=False)
    data = await api.get(_path(agent))
    assert data["turns"][0]["models"] == []
    ident = f"code-{agent.id}-{turn_id}"
    now = datetime.now(UTC).isoformat()
    rows = (
        (ident, "code_turn", "chat-m"),
        (ident, "code_judge", "side-m"),
        (ident, "code_turn", "chat-m"),
        (f"{ident}-cache", "code_compaction", "side-m"),
        (f"code-{agent.id}-{turn_id + 1}", "code_turn", "other-m"),
    )
    for invocation, purpose, model in rows:

        def insert(
            c: sqlite3.Connection,
            invocation: str = invocation,
            purpose: str = purpose,
            model: str = model,
        ) -> None:
            c.execute(
                "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
                " agent_id, provider, call_type, model, status, input_tokens,"
                " output_tokens, cost_pusd, cost_source, invocation_id, purpose)"
                " VALUES (?, ?, ?, ?, 'openai', 'chat', ?, 'ok', 1, 1, ?,"
                " 'price_table', ?, ?)",
                (
                    now,
                    now,
                    now[:10],
                    agent.id,
                    model,
                    int(0.25 * 10**12),
                    invocation,
                    purpose,
                ),
            )

        await api.rig.h.db.run(insert)
    turn = await api.get(_path(agent, f"/turns/{turn_id}"))
    assert turn["models"] == [
        {"purpose": "code_turn", "model": "chat-m", "calls": 2, "cost_usd": 0.5},
        {"purpose": "code_judge", "model": "side-m", "calls": 1, "cost_usd": 0.25},
        {
            "purpose": "code_compaction",
            "model": "side-m",
            "calls": 1,
            "cost_usd": 0.25,
        },
    ]
    assert turn["model"] is None


# ------------------------------------------------ a new conversation (TASK-88)


async def test_two_refusals_show_the_hint_and_a_new_conversation_clears_it(
    api: Api,
) -> None:
    """AC1 and AC4 with the turn rows of the app: two provider refusals in a
    row set the hint. A new conversation clears it, and the next turn sends
    no message of the old conversation."""
    rig = api.rig
    agent = await rig.agent()
    rig.script.reply = lambda _m, _i: _text("OLD_REPLY")
    await api.turn(agent, _chat("OLD_MESSAGE"))

    def refuse(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        msg = "This request was blocked by our safety systems."
        raise ModelHTTPError(400, "gpt", {"message": msg})

    rig.script.reply = refuse
    first = await api.turn(agent)
    page = await api.get(_path(agent))
    assert page["new_conversation_hint"] is False
    assert page["conversation_start"] is None
    second = await api.turn(agent)
    page = await api.get(_path(agent))
    assert page["new_conversation_hint"] is True
    assert [t["id"] for t in page["turns"]][-2:] == [first, second]
    after = await rig.h.db.run(
        lambda c: start_conversation(c, agent.id, datetime.now(UTC).isoformat())
    )
    assert after == second
    page = await api.get(_path(agent))
    assert page["new_conversation_hint"] is False
    assert page["conversation_start"] == second
    rig.script.reply = lambda _m, _i: _text("done")
    await api.turn(agent, _chat("NEW_MESSAGE"))
    messages, _info = rig.script.requests[-1]
    sent = json.dumps([str(m) for m in messages])
    assert "NEW_MESSAGE" in sent
    assert "OLD_MESSAGE" not in sent
    # The old turns stay on the page.
    page = await api.get(_path(agent))
    assert len(page["turns"]) == 4


async def test_an_ok_turn_between_two_refusals_shows_no_hint(api: Api) -> None:
    """Review should-fix 2: the hint needs two refusals in a row. A refusal,
    an ok turn and a refusal give no hint."""
    rig = api.rig
    agent = await rig.agent()

    def refuse(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        msg = "This request was blocked by our safety systems."
        raise ModelHTTPError(400, "gpt", {"message": msg})

    rig.script.reply = refuse
    await api.turn(agent)
    rig.script.reply = lambda _m, _i: _text("done")
    await api.turn(agent)
    rig.script.reply = refuse
    await api.turn(agent)
    page = await api.get(_path(agent))
    assert [t["status"] for t in page["turns"]] == ["failed", "ok", "failed"]
    assert page["new_conversation_hint"] is False


async def test_each_turn_has_a_number_within_its_agent(api: Api) -> None:
    """TASK-119: the turn IDs of two agents interleave, but each agent
    counts its own turns 1, 2, 3. A new conversation does not start the
    count again. The links keep the turn ID."""
    rig = api.rig
    one = await rig.agent(name="One")
    two = await rig.agent(name="Two")
    a1 = await api.turn(one, run=False)
    b1 = await api.turn(two, run=False)
    a2 = await api.turn(one, run=False)
    await rig.h.db.run(
        lambda c: start_conversation(c, one.id, datetime.now(UTC).isoformat())
    )
    a3 = await api.turn(one, run=False)
    page = await api.get(_path(one))
    assert [(t["id"], t["number"]) for t in page["turns"]] == [
        (a1, 1),
        (a2, 2),
        (a3, 3),
    ]
    assert page["turns"][1]["run_id"].endswith(f"-{a2}")
    page = await api.get(_path(two))
    assert [(t["id"], t["number"]) for t in page["turns"]] == [(b1, 1)]
    turn = await api.get(_path(one, f"/turns/{a3}"))
    assert (turn["id"], turn["number"]) == (a3, 3)


async def test_the_goal_route_maps_each_turn_id_to_its_number(api: Api) -> None:
    """TASK-119: the goal file names turns by their ID. The route gives the
    number of each turn of the agent, and leaves out a turn of another
    agent."""
    rig = api.rig
    agent = await rig.agent(name="One")
    other = await rig.agent(name="Two")
    first = await api.turn(agent, run=False)
    foreign = await api.turn(other, run=False)
    second = await api.turn(agent, run=False)
    verdict = {"at": "t", "turn": second, "accepted": False, "summary": "no"}
    _write_goal(
        rig,
        agent,
        verdicts=[verdict],
        history=[
            {"at": "t", "turn": first, "event": "set"},
            {"at": "t", "turn": foreign, "event": "revised"},
        ],
    )
    data = await api.get(_path(agent, "/goal"))
    assert data["turn_numbers"] == {str(first): 1, str(second): 2}
    data = await api.get(_path(other, "/goal"))
    assert data["turn_numbers"] == {}


def test_a_reply_source_has_the_pin_time_and_whether_it_closed_the_pin() -> None:
    """TASK-161: the reply line of the chat shows the time of the pinned
    message and "pin closed". A reply stored before has neither."""
    new, old = wake_sources(
        {
            "chat": [
                {
                    "text": "A",
                    "reply_to": {
                        "pin_id": "p1",
                        "title": "T",
                        "quote": "Q?",
                        "at": "2026-12-05T10:00:00+00:00",
                        "unpinned": True,
                    },
                },
                {"text": "B", "reply_to": {"pin_id": "p1", "title": "T"}},
            ]
        }
    )
    assert new["reply_to"]["at"] == "2026-12-05T10:00:00+00:00"
    assert new["reply_to"]["unpinned"] is True
    assert old["reply_to"]["at"] is None
    assert old["reply_to"]["unpinned"] is False
