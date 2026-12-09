"""The compaction comparison script (TASK-195, scripts/compaction_compare.py).

The chat model is the real ``AnthropicModel`` of the app over a fake
Messages API (``httpx2.MockTransport``), so the on-demand compaction and
the answer runs go through the provider adapter as they would live. No
test calls a provider.

- A compaction request gets a fixed summary that holds no fact.
- An answer request answers each question with its fact when the fact is
  in the request. When a fact is not, the first request searches the work
  log for it (``search_work_log``), and the next request answers from the
  tool results.
- The question model (``FunctionModel``) writes a question with a tag, and
  the test keeps the fact of each tag.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx2
from hagent_app.providers.chat import build_chat_model
from hagent_app.providers.config import ConfigKeySource, ProvidersConfig
from helpers.fake_providers import sse_from_json
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.step_persistence import (
    ContinuableSnapshot,
    FileStepStore,
    RunRecord,
)

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the annotations of the module by its name.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cc = _load("compaction_compare")

CHAT = "anthropic:claude-opus-5-5"
QUESTION = "openai:question"
SUMMARY = "Summary: the agent read the modules and fixed the limits."
STEPS = 30
FIRST_RESET = 20
FILLER = "the agent read more of the file and found nothing new here " * 40


def _result(i: int) -> str:
    return f"name = sensor_value_{i}\nlimit = {1000 + i * 7}\n{FILLER}"


def _step(i: int, rid: str) -> list[ModelMessage]:
    call = f"c{i}"
    return [
        ModelResponse(
            parts=[
                ToolCallPart(
                    "read_file", {"path": f"src/mod_{i}.py"}, tool_call_id=call
                )
            ],
            run_id=rid,
        ),
        ModelRequest(
            parts=[ToolReturnPart("read_file", _result(i), tool_call_id=call)],
            run_id=rid,
        ),
    ]


def _entry(seq: int, rid: str, i: int | None) -> dict[str, Any]:
    content = _result(i) if i is not None else "An earlier turn."
    return {
        "key": f"{rid}:{seq}",
        "run_id": rid,
        "step": seq,
        "context": 0,
        "kind": "tool" if i is not None else "text",
        "tool_name": "read_file" if i is not None else None,
        "tool_call_id": f"c{i}" if i is not None else None,
        "parent_tool_call_id": None,
        "args": json.dumps({"path": f"src/mod_{i}.py"}) if i is not None else None,
        "outcome": "success" if i is not None else None,
        "content": content,
        "chars": len(content),
        "timestamp": "2026-12-09T10:00:00Z",
        "seq": seq,
    }


async def _store(root: Path) -> Path:
    """A history store: run-0 is an earlier turn, run-1 a turn with two
    resets (after step 20 and after step 30)."""
    store_dir = root / "brain" / ".hagent" / "history"
    store = FileStepStore(store_dir, media_store=None)
    earlier: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("Check the sensors.")], run_id="run-0"),
        ModelResponse(parts=[TextPart("All sensors are fine.")], run_id="run-0"),
    ]
    prompt = ModelRequest(
        parts=[UserPromptPart("Fix the limits in the modules.")],
        instructions="You are a code agent.",
        run_id="run-1",
    )
    final: list[ModelMessage] = [
        *earlier,
        prompt,
        ModelResponse(parts=[TextPart("Done.")], run_id="run-1"),
    ]
    for rid, messages in (("run-0", earlier), ("run-1", final)):
        await store.register_run(
            RunRecord(run_id=rid, conversation_id="code:a", agent_name="code")
        )
        await store.save_snapshot(
            ContinuableSnapshot(run_id=rid, step_index=1, messages=messages)
        )
    lines = [
        [m for i in range(FIRST_RESET) for m in _step(i, "run-1")],
        [m for i in range(FIRST_RESET, STEPS) for m in _step(i, "run-1")],
    ]
    (store_dir / "run-1" / "compacted-steps.jsonl").write_text(
        "".join(
            json.dumps(ModelMessagesTypeAdapter.dump_python(line, mode="json")) + "\n"
            for line in lines
        )
    )
    (store_dir / "run-0" / "work-log.jsonl").write_text(
        json.dumps(_entry(1, "run-0", None)) + "\n"
    )
    (store_dir / "run-1" / "work-log.jsonl").write_text(
        "".join(json.dumps(_entry(i + 2, "run-1", i)) + "\n" for i in range(STEPS))
    )
    return root / "brain"


def _without_own_searches(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages without the search calls of the fake (their input is
    the fact) and without the error results of a search."""
    out = []
    for message in messages:
        content = message["content"]
        if isinstance(content, list):
            content = [
                block
                for block in content
                if not (
                    block.get("type") == "tool_use"
                    and block.get("name") == "search_work_log"
                )
                and not (block.get("type") == "tool_result" and block.get("is_error"))
            ]
        out.append({**message, "content": content})
    return out


class FakeAnthropic:
    """The fake Messages API and the fake question model."""

    def __init__(self, *, refuse_full_history: bool = False) -> None:
        # True: refuse each answer request on the full history (the
        # baseline), as the provider refuses a prompt that is too long.
        self.refuse_full_history = refuse_full_history
        self.tags: dict[str, str] = {}
        self.bodies: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []

    def question(self, messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        text = json.dumps(ModelMessagesTypeAdapter.dump_python(messages, mode="json"))
        match = re.search(r"The value `([^`]*)` occurs", text)
        assert match is not None
        tag = f"Q{len(self.tags)}"
        self.tags[tag] = match.group(1)
        return ModelResponse(parts=[TextPart(f"Which value has the tag {tag}?")])

    def _reply(self, body: dict[str, Any]) -> dict[str, Any]:
        usage = {
            "input_tokens": 2000,
            "output_tokens": 30,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        }
        base = {
            "id": f"msg_{len(self.bodies)}",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "stop_sequence": None,
            "usage": usage,
        }
        if "compaction" in body:
            return {
                **base,
                "content": [{"type": "compaction", "content": SUMMARY}],
                "stop_reason": "compaction",
            }
        raw = json.dumps(body["messages"])
        asked = re.findall(r"(\d+)\. Which value has the tag (Q\d+)\?", raw)
        # A result of an own search, not a kept tool result of the history.
        searched = '"tool_use_id": "toolu_Q' in raw
        text = json.dumps(_without_own_searches(body["messages"]))
        missing = [tag for _n, tag in asked if self.tags[tag] not in text]
        tools = {t.get("name") for t in body.get("tools", [])}
        if missing and not searched and "search_work_log" in tools:
            return {
                **base,
                "content": [
                    {
                        "type": "tool_use",
                        "id": f"toolu_{tag}",
                        "name": "search_work_log",
                        "input": {"query": self.tags[tag]},
                    }
                    for tag in missing
                ],
                "stop_reason": "tool_use",
            }
        lines = [
            f"{n}. {self.tags[tag] if self.tags[tag] in text else 'UNKNOWN'}"
            for n, tag in asked
        ]
        return {
            **base,
            "content": [{"type": "text", "text": "\n".join(lines)}],
            "stop_reason": "end_turn",
        }

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        self.headers.append(dict(request.headers))
        raw = json.dumps(body["messages"])
        if (
            self.refuse_full_history
            and "Which value has the tag" in raw
            and "sensor_value_1\\n" in raw
        ):
            return httpx2.Response(
                400,
                json={
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "message": "prompt is too long",
                    },
                },
            )
        reply = self._reply(body)
        if body.get("stream"):
            sse = sse_from_json(reply)
            assert sse is not None
            return httpx2.Response(
                200, content=sse.encode(), headers={"content-type": "text/event-stream"}
            )
        return httpx2.Response(200, json=reply)

    def build(self, spec: str) -> Any:
        if spec == QUESTION:
            return FunctionModel(self.question)
        provider, _, model = spec.partition(":")
        assert provider == "anthropic"
        config = ProvidersConfig(
            anthropic_api_key="sk-ant-test-0000",
            base_urls={"anthropic": "https://api.anthropic.test"},
        )
        return build_chat_model(
            "anthropic",
            model,
            ConfigKeySource(config, env={}),
            config,
            httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle)),
            read_timeout=60,
            compaction_timeout=600,
        )


async def test_the_points_come_from_the_steps_file(tmp_path: Path) -> None:
    brain = await _store(tmp_path)
    [first] = await cc.load_points(brain, every=False, last=0)
    assert first.id == "history/run-1#1"
    calls = cc._calls(first.messages)
    assert calls == {f"c{i}" for i in range(FIRST_RESET)}
    # The earlier turn and the prompt come first.
    assert isinstance(first.messages[0], ModelRequest)
    assert first.messages[0].run_id == "run-0"
    assert first.messages[2].parts[0].content == "Fix the limits in the modules."
    # The work log holds the earlier turn and the steps up to the point,
    # never a later step.
    logged = {e["tool_call_id"] for e in first.work_log}
    assert logged == {None, *calls}
    every = await cc.load_points(brain, every=True, last=0)
    assert [p.id for p in every] == ["history/run-1#1", "history/run-1#2"]
    assert cc._calls(every[1].messages) == {f"c{i}" for i in range(STEPS)}
    assert len(every[1].work_log) == STEPS + 1


async def test_the_comparison_runs_end_to_end_with_a_fake_anthropic_model(
    tmp_path: Path,
) -> None:
    brain = await _store(tmp_path)
    fake = FakeAnthropic()
    out = tmp_path / "out"
    code = await cc.main(
        [
            str(brain),
            "--chat-model",
            CHAT,
            "--question-model",
            QUESTION,
            "--questions",
            "4",
            "--out",
            str(out),
        ],
        build=fake.build,
    )
    assert code == 0
    rows = json.loads((out / "rows.json").read_text())
    by = {r["strategy"]: r for r in rows}
    assert set(by) == {"reset", "summary"}
    for row in rows:
        assert row["error"] is None
        assert row["tokens_after"] < row["tokens_before"]
        assert len(row["questions"]) == 4
        # Each removed fact is in the work log, so both strategies find it.
        assert row["recall"] == 1.0
        assert row["answer_tool_calls"] > 0
        assert row["baseline_recall"] == 1.0
        assert row["next_turn_usd"] is not None
    # Both strategies answer the same questions.
    assert [q["fact"] for q in by["reset"]["questions"]] == [
        q["fact"] for q in by["summary"]["questions"]
    ]
    # The reset makes no model call. The summary is one metered compaction
    # request with the beta and the parameter.
    assert by["reset"]["compaction"]["requests"] == 0
    assert by["summary"]["compaction"]["requests"] == 1
    assert by["summary"]["compaction"]["cost_usd"] > 0
    compactions = [b for b in fake.bodies if "compaction" in b]
    assert len(compactions) == 1
    # The compaction sends the app compaction limit (N3 of the review).
    assert compactions[0]["max_tokens"] == 16_000
    index = fake.bodies.index(compactions[0])
    assert "compact-2026-09-04" in fake.headers[index].get("anthropic-beta", "")
    # A later request sends the summary, not the history before it.
    after = [
        b for b in fake.bodies[index + 1 :] if SUMMARY in json.dumps(b["messages"])
    ]
    assert after
    assert all("sensor_value_1\\n" not in json.dumps(b["messages"]) for b in after)
    report = (out / "report.md").read_text()
    assert "| reset | 1 | 0 |" in report
    assert "| summary | 1 | 0 |" in report


async def test_without_the_work_log_the_removed_facts_are_lost(
    tmp_path: Path,
) -> None:
    brain = await _store(tmp_path)
    fake = FakeAnthropic()
    out = tmp_path / "out"
    await cc.main(
        [
            str(brain),
            "--chat-model",
            CHAT,
            "--question-model",
            QUESTION,
            "--questions",
            "3",
            "--no-work-log",
            "--no-baseline",
            "--strategies",
            "reset",
            "--out",
            str(out),
        ],
        build=fake.build,
    )
    [row] = json.loads((out / "rows.json").read_text())
    assert row["recall"] == 0.0
    assert row["answer_tool_calls"] == 0


async def test_a_model_without_on_demand_compaction_gives_an_error_row(
    tmp_path: Path,
) -> None:
    brain = await _store(tmp_path)
    fake = FakeAnthropic()
    points = await cc.load_points(brain, every=False, last=0)
    chat = cc.ce.ModelSpec(QUESTION, FunctionModel(fake.question))
    models = cc.ce.Models(chat=chat, summary=chat, question=chat)
    pricer = cc.ce.Pricer(cc.ce.PriceTable({}))
    rows = await cc.compare(
        points, models, pricer, cc.Options(strategies=("summary",), questions=2)
    )
    [row] = rows
    assert row.error is not None
    assert row.questions == []


async def test_a_failed_baseline_keeps_the_rows_of_each_point(
    tmp_path: Path,
) -> None:
    """S2: the provider refuses the baseline on the full history. Each
    point records the failure, and the output holds the rows."""
    brain = await _store(tmp_path)
    fake = FakeAnthropic(refuse_full_history=True)
    out = tmp_path / "out"
    code = await cc.main(
        [
            str(brain),
            "--chat-model",
            CHAT,
            "--question-model",
            QUESTION,
            "--questions",
            "2",
            "--points",
            "all",
            "--out",
            str(out),
        ],
        build=fake.build,
    )
    assert code == 0
    rows = json.loads((out / "rows.json").read_text())
    assert {r["point"] for r in rows} == {"history/run-1#1", "history/run-1#2"}
    for row in rows:
        assert row["error"] is None
        assert row["recall"] == 1.0
        assert row["baseline_recall"] is None
        assert row["point_error"].startswith("baseline: ")
    assert "baseline: " in (out / "report.md").read_text()
