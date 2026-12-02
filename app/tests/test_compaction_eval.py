"""The compaction evaluation script (TASK-122, scripts/compaction_eval.py).

The tests use fake models (``FunctionModel``) and a synthetic history. No
test calls a provider.

- The summary model writes a fixed summary.
- The judge keeps one step verbatim and rates the others low.
- The question model writes a question with a tag, and the test keeps the
  fact of each tag.
- The chat model answers a question with its fact when the fact is in the
  history that it gets, else with UNKNOWN. So the recall of a strategy is
  the share of its questions whose fact the compacted history still holds.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from hagent_app.code.conversation import ConversationRunner
from hagent_app.providers.errors import MissingKeyError
from hagent_app.providers.prices import PriceTable
from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import (
    CapabilityLoadDeltaPart,
    CompactionPart,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ModelSettingsDeltaPart,
    OperatorSource,
    RetryFeedbackPart,
    RetryInfo,
    SystemPromptPart,
    TextPart,
    ToolAvailabilityDeltaPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.compaction import (
    ClearToolResults,
    CompactionReceiptPart,
    SummarizingCompaction,
    TieredCompaction,
)
from pydantic_ai_harness.step_persistence import (
    ContinuableSnapshot,
    FileStepStore,
    RunRecord,
)

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "compaction_eval", ROOT / "scripts" / "compaction_eval.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the annotations of the module by its name.
    sys.modules["compaction_eval"] = module
    spec.loader.exec_module(module)
    return module


ce = _load()

STEPS = 40
FILLER = "the agent read more of the file and found nothing new here " * 60
SUMMARY_TEXT = "Summary: the agent read the modules. The first limit was 1000."
KEPT_STEP = "src/module_3.py"


def _number(i: int) -> int:
    return 1000 + i * 7


def _history(steps: int = STEPS) -> list[ModelMessage]:
    """A synthetic code turn: each step reads one file. Each result holds a
    path, an identifier, a number and an error line."""
    messages: list[ModelMessage] = [
        ModelRequest(
            parts=[
                SystemPromptPart("You are a code agent."),
                UserPromptPart("Fix the limits in the modules."),
            ]
        )
    ]
    for i in range(steps):
        call = f"c{i}"
        messages.append(
            ModelResponse(
                parts=[
                    ToolCallPart(
                        "read_file", {"path": f"src/module_{i}.py"}, tool_call_id=call
                    )
                ]
            )
        )
        messages.append(
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        "read_file",
                        f"name = sensor_value_{i}\nlimit = {_number(i)}\n"
                        f"ValueError: bad value in row {i}\n{FILLER}",
                        tool_call_id=call,
                    )
                ]
            )
        )
    messages.append(ModelResponse(parts=[TextPart("Done.")]))
    return messages


def _text_of(messages: list[ModelMessage]) -> str:
    chunks: list[str] = []
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                chunks.append(part.args_as_json_str())
            elif isinstance(part, ToolReturnPart):
                chunks.append(part.model_response_str())
            else:
                content = getattr(part, "content", None)
                if isinstance(content, str):
                    chunks.append(content)
    return "\n".join(chunks)


class Fakes:
    """The fake models and what they saw."""

    def __init__(self) -> None:
        self.tags: dict[str, str] = {}
        self.judged = 0
        self.answer_requests: list[list[ModelMessage]] = []

    def summary(self, _messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(SUMMARY_TEXT)])

    def judge(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.judged += 1
        keep = KEPT_STEP in _text_of(messages)
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {
                        "needed_verbatim": 0.9 if keep else 0.1,
                        "still_matters": 0.2,
                    },
                )
            ]
        )

    def question(self, messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        prompt = _text_of(messages)
        match = re.search(r"The value `([^`]*)` occurs", prompt)
        assert match is not None
        tag = f"Q{len(self.tags)}"
        self.tags[tag] = match.group(1)
        return ModelResponse(parts=[TextPart(f"Which value has the tag {tag}?")])

    def chat(self, messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        self.answer_requests.append(messages)
        last = messages[-1]
        assert isinstance(last, ModelRequest)
        prompt = _text_of([last])
        # The earlier messages, and a transcript in the prompt
        # (--answer-mode transcript).
        context = _text_of(messages[:-1]) + prompt.split("Answer each question")[0]
        lines = []
        for n, tag in re.findall(
            r"^(\d+)\. Which value has the tag (Q\d+)\?", prompt, re.M
        ):
            fact = self.tags[tag]
            lines.append(f"{n}. {fact if fact in context else 'UNKNOWN'}")
        return ModelResponse(parts=[TextPart("\n".join(lines))])

    def models(self, *, grade: bool = False) -> Any:
        return ce.Models(
            chat=ce.ModelSpec("openai:chat", FunctionModel(self.chat)),
            summary=ce.ModelSpec("openai:summary", FunctionModel(self.summary)),
            question=ce.ModelSpec("openai:question", FunctionModel(self.question)),
            judge=ce.ModelSpec("openai-decisions:judge", FunctionModel(self.judge)),
            grade=(
                ce.ModelSpec(
                    "openai:grade",
                    FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart("NO")])),
                )
                if grade
                else None
            ),
        )


def _pricer() -> Any:
    return ce.Pricer(PriceTable({"openai:summary": {"input": 1, "output": 2}}))


# Each strategy path


@pytest.mark.parametrize("strategy", ce.STRATEGIES)
async def test_each_strategy_compacts_and_scores(strategy: str) -> None:
    fakes = Fakes()
    options = ce.Options(strategies=(strategy,), questions=6, target_fraction=0.5)
    history = ce.History("synthetic", _history())

    [row] = await ce.evaluate_history(history, fakes.models(), _pricer(), options)

    assert row.error is None
    assert row.tokens_after < row.tokens_before
    assert row.target_tokens == row.tokens_before // 2
    assert row.meter_matches_run_usage is True
    roles = row.compaction["by_role"]
    match strategy:
        case "summarize":
            assert set(roles) == {"summary"}
            # The summary model has a price; the cost is known.
            assert row.compaction["cost_usd"] > 0
            assert row.compaction["unpriced_requests"] == 0
        case "relevance":
            assert set(roles) == {"judge"}
            assert fakes.judged > 0
        case "relevance-summary":
            assert set(roles) == {"judge", "summary"}
        case "clear" | "tiered":
            # ClearToolResults reaches the target: no model call.
            assert row.compaction["requests"] == 0
    assert row.questions
    assert row.removed_facts >= len(row.questions)
    # The fake chat model answers only from the history that it gets: the
    # questions come from the removed part, so the fakes get each answer
    # right only from a summary or a truncated result.
    assert row.recall is not None
    # On the full history the fake answers every question.
    assert row.baseline_recall == 1.0
    assert all(q.baseline_match == "exact" for q in row.questions)
    # The answer requests are well-formed: each call has its return.
    for request in fakes.answer_requests:
        _assert_paired(request)


async def test_tiered_summarizes_when_clearing_misses_the_target() -> None:
    fakes = Fakes()
    options = ce.Options(
        strategies=("clear", "tiered"), questions=3, target_fraction=0.05
    )
    clear, tiered = await ce.evaluate_history(
        ce.History("h", _history()), fakes.models(), _pricer(), options
    )
    assert clear.error is None
    assert clear.target_reached is False
    assert clear.compaction["requests"] == 0
    assert tiered.error is None
    assert set(tiered.compaction["by_role"]) == {"summary"}
    assert tiered.meter_matches_run_usage is True
    assert tiered.tokens_after < clear.tokens_after


async def test_summary_strategy_recalls_a_fact_of_its_summary() -> None:
    fakes = Fakes()
    options = ce.Options(strategies=("summarize",), questions=200, baseline=False)
    [row] = await ce.evaluate_history(
        ce.History("h", _history()), fakes.models(), _pricer(), options
    )
    hits = {q.fact for q in row.questions if q.match == "exact"}
    # "1000" is only in the summary: it is a removed fact, and the summary
    # holds it.
    assert "1000" in hits
    assert row.recall is not None
    assert 0 < row.recall < 1


async def test_relevance_keeps_the_judged_step_out_of_the_questions() -> None:
    fakes = Fakes()
    options = ce.Options(strategies=("relevance",), questions=500, baseline=False)
    [row] = await ce.evaluate_history(
        ce.History("h", _history()), fakes.models(), _pricer(), options
    )
    facts = {q.fact for q in row.questions}
    # The judge kept step 3 verbatim, so its facts are not removed.
    assert str(_number(3)) not in facts
    assert "sensor_value_3" not in facts
    # The other steps were cut to their start or dropped: facts of the
    # dropped steps are removed.
    assert facts
    assert all(f != str(_number(3)) for f in facts)


async def test_a_history_under_the_target_is_skipped() -> None:
    options = ce.Options(strategies=("summarize",), target_tokens=10**9)
    [row] = await ce.evaluate_history(
        ce.History("h", _history(2)), Fakes().models(), _pricer(), options
    )
    assert row.error == "history is under the target"
    assert row.tokens_after is None


async def test_a_failed_strategy_is_one_error_row() -> None:
    def broken(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        msg = "provider down"
        raise RuntimeError(msg)

    models = Fakes().models()
    models.summary = ce.ModelSpec("openai:summary", FunctionModel(broken))
    options = ce.Options(strategies=("summarize", "clear"), baseline=False)
    rows = await ce.evaluate_history(
        ce.History("h", _history()), models, _pricer(), options
    )
    assert rows[0].error is not None
    assert "provider down" in rows[0].error
    assert rows[1].error is None


async def test_grade_model_is_a_separate_column() -> None:
    fakes = Fakes()

    def wrong(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        response = fakes.chat(messages, info)
        text = response.text or ""
        return ModelResponse(parts=[TextPart(text.replace("UNKNOWN", "maybe 7"))])

    models = fakes.models(grade=True)
    models.chat = ce.ModelSpec("openai:chat", FunctionModel(wrong))
    options = ce.Options(strategies=("clear",), questions=4, baseline=False)
    [row] = await ce.evaluate_history(
        ce.History("h", _history()), models, _pricer(), options
    )
    graded = [q for q in row.questions if q.match == "none"]
    assert graded
    assert all(q.graded is False for q in graded)
    assert row.graded_recall == row.recall
    assert row.evaluation["by_role"]["grade"]["requests"] == len(graded)


# Question selection


def test_questions_come_only_from_the_removed_part() -> None:
    original = _history(4)
    # A compacted history: the head, a summary that holds the number of
    # step 0, step 1 truncated to its first line, and step 3 verbatim.
    step1 = original[4]
    assert isinstance(step1, ModelRequest)
    result = step1.parts[0]
    assert isinstance(result, ToolReturnPart)
    truncated = ToolReturnPart(
        "read_file",
        result.model_response_str().splitlines()[0] + " [truncated]",
        tool_call_id="c1",
    )
    compacted: list[ModelMessage] = [
        original[0],
        ModelRequest(
            parts=[
                CompactionPart(
                    content=f"The limit of step 0 was {_number(0)}.",
                    metadata={ce.SUMMARY_METADATA_KEY: True},
                )
            ]
        ),
        original[3],
        ModelRequest(parts=[truncated]),
        *original[7:],
    ]
    ordered = ce.order_facts(ce.extract_facts(ce.units(original)), seed=0)
    removed = {f.value for f in ce.removed_facts(ordered, ce.kept_text(compacted))}

    # The summary is not kept text: the fact that only it holds is removed.
    assert str(_number(0)) in removed
    # The truncated result keeps its first line.
    assert "sensor_value_1" not in removed
    assert str(_number(1)) in removed
    # Step 3 is verbatim: none of its facts are removed.
    assert not {"src/module_3.py", "sensor_value_3", str(_number(3))} & removed
    assert "ValueError: bad value in row 3" not in removed
    # Step 2 is gone.
    assert {"src/module_2.py", "sensor_value_2", str(_number(2))} <= removed
    assert "ValueError: bad value in row 2" in removed
    # The system prompt and the first prompt hold no candidate facts.
    assert all(f.source != "SystemPromptPart" for f in ordered)


def test_fact_kinds_and_order_are_deterministic() -> None:
    facts = ce.extract_facts(ce.units(_history(6)))
    kinds = {f.kind for f in facts}
    assert kinds == {"error", "path", "identifier", "number"}
    first = [f.value for f in ce.order_facts(facts, seed=3)]
    again = [
        f.value for f in ce.order_facts(ce.extract_facts(ce.units(_history(6))), 3)
    ]
    assert first == again
    # The kinds take turns.
    assert [f.kind for f in ce.order_facts(facts, 3)[:4]] == [
        "error",
        "path",
        "identifier",
        "number",
    ]
    # Short numbers are not facts.
    assert not any(f.value in {"0", "1", "12"} for f in facts)


async def test_a_question_that_holds_its_answer_is_dropped() -> None:
    def leaky(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        fact = re.search(r"The value `([^`]*)` occurs", _text_of(messages))
        assert fact is not None
        return ModelResponse(parts=[TextPart(f"Is it {fact.group(1)}?")])

    bank = ce.QuestionBank(FunctionModel(leaky))
    facts = ce.extract_facts(ce.units(_history(2)))
    assert await bank.pick(facts, 3) == []
    assert all(q is None for q in bank.questions.values())


# Scoring


@pytest.mark.parametrize(
    ("expected", "given", "result"),
    [
        ("src/module_1.py", "src/module_1.py", "exact"),
        ("src/module_1.py", "`src/module_1.py`.", "exact"),
        ("1,000", "1000", "exact"),
        ("ValueError: bad value", "valueerror:  BAD value", "exact"),
        ("1007", "The limit is 1007.", "contains"),
        ("1007", "10070", "none"),
        ("1007", "21007", "none"),
        ("100", "1007", "none"),
        ("1007", "UNKNOWN", "none"),
        ("1007", "", "none"),
        ("1007", "1007 " + "and many more values " * 10, "none"),
    ],
)
def test_score(expected: str, given: str, result: str) -> None:
    assert ce.score(expected, given) == result


def test_parse_answers() -> None:
    text = "Here:\n1. a\n2) b\n2. again\n4: d\n9. out of range"
    assert ce.parse_answers(text, 4) == ["a", "b", "", "d"]


def test_answer_request_pairs_tool_calls() -> None:
    history = _history(2)
    # An interrupted turn: a call without a return, and a return without a call.
    history.append(
        ModelResponse(
            parts=[ToolCallPart("read_file", {"path": "x.py"}, tool_call_id="lost")]
        )
    )
    history.insert(
        1,
        ModelRequest(
            parts=[ToolReturnPart("read_file", "orphan", tool_call_id="none")]
        ),
    )
    question = ce.Question(1, "1000", "number", "s", "Which limit?")
    messages = ce.answer_messages(history, [question], "native")
    _assert_paired(messages)
    text = _text_of(messages)
    assert "orphan" not in text
    assert "x.py" not in text
    assert "1. Which limit?" in text


def test_transcript_mode_sends_one_prompt() -> None:
    question = ce.Question(1, "1000", "number", "s", "Which limit?")
    [message] = ce.answer_messages(_history(2), [question], "transcript")
    assert isinstance(message, ModelRequest)
    text = _text_of([message])
    assert "<transcript>" in text
    assert "src/module_1.py" in text


def _assert_paired(messages: list[ModelMessage]) -> None:
    calls = {
        p.tool_call_id
        for m in messages
        if isinstance(m, ModelResponse)
        for p in m.parts
        if isinstance(p, ToolCallPart)
    }
    returns = {
        p.tool_call_id
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert calls == returns


# The app chain


def _init_fields(value: Any) -> dict[str, Any]:
    return {
        f.name: getattr(value, f.name)
        for f in fields(value)
        if f.init and f.name not in ("model", "steps")
    }


def test_tiered_strategy_is_the_app_chain() -> None:
    summary = FunctionModel(Fakes().summary)
    chat = FunctionModel(Fakes().chat)
    target = 120_000
    [app] = ConversationRunner._compaction(
        cast(Any, None), chat, summary, target, native=False
    )
    mine = ce.build_strategy("tiered", target, summary=summary, judge=None)
    assert isinstance(app, TieredCompaction)
    assert isinstance(mine, TieredCompaction)
    assert app.target_tokens == mine.target_tokens == target
    assert [type(t) for t in app.tiers] == [type(t) for t in mine.tiers]
    for app_tier, my_tier in zip(app.tiers, mine.tiers, strict=True):
        assert _init_fields(app_tier) == _init_fields(my_tier)
    assert isinstance(mine.tiers[0], ClearToolResults)
    assert isinstance(mine.tiers[1], SummarizingCompaction)


def test_each_strategy_is_a_new_instance() -> None:
    judge = FunctionModel(Fakes().judge)
    summary = FunctionModel(Fakes().summary)
    first = ce.build_strategy("relevance", 100, summary=summary, judge=judge)
    second = ce.build_strategy("relevance", 100, summary=summary, judge=judge)
    assert first is not second
    with pytest.raises(ValueError, match="judge"):
        ce.build_strategy("relevance", 100, summary=summary, judge=None)
    with pytest.raises(ValueError, match="unknown"):
        ce.build_strategy("other", 100, summary=summary, judge=judge)


def test_file_key_of_read_file() -> None:
    assert ce.file_key(ToolCallPart("write_file", {"path": "a.py"})) is None
    full = ce.file_key(ToolCallPart("read_file", {"path": "a.py"}))
    part = ce.file_key(ToolCallPart("read_file", {"path": "a.py", "offset": 40}))
    assert full is not None
    assert full != part


# Models, keys and prices


def test_models_come_from_the_environment() -> None:
    env = {"OPENAI_API_KEY": "sk-test", "HAGENT_OPENROUTER_API_KEY": "or-test"}
    assert ce.build_model("openai:gpt-test", env).model_name == "gpt-test"
    assert ce.build_model("openrouter:vendor/model", env).model_name == "vendor/model"
    assert ce.build_model("openai-decisions:gpt-6-luna", env).model_name == "gpt-6-luna"
    with pytest.raises(MissingKeyError):
        ce.build_model("openrouter:vendor/model", {})
    with pytest.raises(ValueError, match="provider:model"):
        ce.parse_model_spec("gpt-test")
    with pytest.raises(ValueError, match="provider:model"):
        ce.parse_model_spec("anthropic:claude")


async def test_metered_model_prices_each_request() -> None:
    ledger = ce.Ledger()
    pricer = _pricer()
    reply = FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart("hi")]))
    priced = ce.ModelSpec("openai:summary", reply).metered("summary", ledger, pricer)
    unpriced = ce.ModelSpec("openai:no-such-model", reply).metered("x", ledger, pricer)
    request = [ModelRequest(parts=[UserPromptPart("hello")])]
    await priced.request(request, None, ModelRequestParameters())
    await unpriced.request(request, None, ModelRequestParameters())
    totals = ledger.totals()
    assert totals["requests"] == 2
    assert totals["unpriced_requests"] == 1
    assert totals["cost_usd"] > 0
    assert ledger.calls[0].price_source == "override"
    assert ledger.calls[1].cost_usd is None


# Histories and output


async def test_load_histories(tmp_path: Path) -> None:
    store_dir = tmp_path / "brain" / ".hagent" / "history"
    store = FileStepStore(store_dir, media_store=None)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for turn in range(3):
        rid = f"run-{turn}"
        await store.register_run(
            RunRecord(
                run_id=rid,
                conversation_id="code:a",
                agent_name="code",
                started_at=start + timedelta(minutes=turn),
            )
        )
        await store.save_snapshot(
            ContinuableSnapshot(run_id=rid, step_index=1, messages=_history(turn + 1))
        )
    raw = ModelMessagesTypeAdapter.dump_python(_history(2), mode="json")
    (tmp_path / "list.json").write_text(json.dumps(raw))
    (tmp_path / "snap.json").write_text(json.dumps({"messages": raw}))

    newest = await ce.load_histories([tmp_path / "brain"], last=1)
    assert [h.id for h in newest] == ["history/run-2"]
    assert len(newest[0].messages) == len(_history(3))
    every = await ce.load_histories([store_dir], last=0)
    assert [h.id for h in every] == ["history/run-0", "history/run-1", "history/run-2"]
    one = await ce.load_histories([store_dir / "run-1"], last=1)
    assert [h.id for h in one] == ["run-1"]
    files = await ce.load_histories([tmp_path / "list.json", tmp_path / "snap.json"], 1)
    assert [len(h.messages) for h in files] == [len(_history(2))] * 2
    with pytest.raises(FileNotFoundError):
        await ce.load_histories([tmp_path / "missing"], 1)


async def test_report_has_a_table_per_strategy(tmp_path: Path) -> None:
    options = ce.Options(strategies=("clear", "summarize"), questions=3)
    rows = await ce.evaluate_history(
        ce.History("h", _history()), Fakes().models(), _pricer(), options
    )
    ce.write_output(tmp_path / "out", rows, options)
    text = (tmp_path / "out" / "report.md").read_text()
    assert "## Summary" in text
    assert "## clear" in text
    assert "## summarize" in text
    assert text.count("| History |") == 2
    payload = json.loads((tmp_path / "out" / "rows.json").read_text())
    assert [r["strategy"] for r in payload["rows"]] == ["clear", "summarize"]
    assert payload["rows"][0]["questions"][0]["question"].startswith("Which value")


def test_command_line_options() -> None:
    args = ce.parse_args(
        [
            "h1",
            "--out",
            "o",
            "--chat-model",
            "openai:a",
            "--summary-model",
            "openai:b",
            "--strategies",
            "clear,tiered",
            "--target-tokens",
            "5000",
        ]
    )
    options = ce.options_of(args)
    assert options.strategies == ("clear", "tiered")
    assert options.target_tokens == 5000
    built: list[str] = []

    def build(spec: str) -> Any:
        built.append(spec)
        return FunctionModel(Fakes().summary)

    models = ce.models_of(args, build)
    assert models.question is models.summary
    assert models.judge is None
    assert built == ["openai:b", "openai:a"]
    with pytest.raises(SystemExit):
        ce.options_of(
            ce.parse_args([*["h", "--out", "o"], *_models(), "--strategies", "x"])
        )


def _models() -> list[str]:
    return ["--chat-model", "openai:a", "--summary-model", "openai:b"]


async def test_main_runs_every_strategy(tmp_path: Path) -> None:
    store_dir = tmp_path / "brain" / ".hagent" / "history"
    store = FileStepStore(store_dir, media_store=None)
    await store.register_run(
        RunRecord(run_id="run-1", conversation_id="code:a", agent_name="code")
    )
    await store.save_snapshot(
        ContinuableSnapshot(run_id="run-1", step_index=1, messages=_history())
    )
    fakes = Fakes()
    roles = {
        "openai:chat": fakes.chat,
        "openai:summary": fakes.summary,
        "openai:question": fakes.question,
        "openai-decisions:judge": fakes.judge,
    }

    def build(spec: str) -> Any:
        return FunctionModel(roles[spec])

    out = tmp_path / "out"
    code = await ce.main(
        [
            str(tmp_path / "brain"),
            "--out",
            str(out),
            "--chat-model",
            "openai:chat",
            "--summary-model",
            "openai:summary",
            "--question-model",
            "openai:question",
            "--judge-model",
            "openai-decisions:judge",
            "--questions",
            "2",
        ],
        build,
    )
    assert code == 0
    payload = json.loads((out / "rows.json").read_text())
    assert [r["strategy"] for r in payload["rows"]] == list(ce.STRATEGIES)
    assert all(r["error"] is None for r in payload["rows"])
    assert all(r["questions"] for r in payload["rows"])
    report = (out / "report.md").read_text()
    assert all(f"## {name}" in report for name in ce.STRATEGIES)


# Harness-only parts (a recorded history holds them)


def _harness_history() -> list[ModelMessage]:
    """The synthetic history with the parts that only the harness reads: a
    model request fails on each of them unless ``prepare_messages`` drops or
    renders it first."""
    history = _history()
    history.insert(
        3,
        ModelRequest(
            parts=[
                CapabilityLoadDeltaPart(loaded=["skills"]),
                ToolAvailabilityDeltaPart(tools_added=["read_file"]),
                ModelSettingsDeltaPart(settings={"thinking": "low"}),
                RetryFeedbackPart(
                    "Reply in plain text.", retry=RetryInfo("model_retry")
                ),
            ]
        ),
    )
    history.insert(
        1,
        ModelRequest(
            parts=[
                CompactionPart(
                    content="An earlier summary.",
                    metadata={ce.SUMMARY_METADATA_KEY: True},
                ),
                CompactionReceiptPart(
                    source=OperatorSource(), content="Compacted 4 earlier steps."
                ),
            ]
        ),
    )
    return history


async def test_direct_requests_prepare_harness_parts() -> None:
    fakes = Fakes()
    history = _harness_history()
    raw = FunctionModel(fakes.chat)
    fakes.tags["Q0"] = str(_number(2))
    question = ce.Question(
        1, str(_number(2)), "number", "s", "Which value has the tag Q0?"
    )
    # Without preparation, the fake model refuses the parts, as a provider
    # adapter does.
    with pytest.raises(UserError, match="prepare_messages"):
        await raw.request(
            ce.answer_messages(history, [question], "native"),
            None,
            ModelRequestParameters(),
        )
    ledger = ce.Ledger()
    metered = ce.ModelSpec("openai:chat", raw).metered("answer", ledger, _pricer())
    for mode in ("native", "transcript"):
        answers, _ = await ce.answer(metered, history, [question], mode=mode, batch=5)
        assert answers == [str(_number(2))]
    grader = FunctionModel(lambda _m, _i: ModelResponse(parts=[TextPart("YES")]))
    assert await ce.grade(grader, "1000", "one thousand") is True
    assert len(ledger.calls) == 2


@pytest.mark.parametrize("strategy", ce.STRATEGIES)
async def test_strategies_run_on_harness_parts(strategy: str) -> None:
    fakes = Fakes()
    options = ce.Options(strategies=(strategy,), questions=4)
    [row] = await ce.evaluate_history(
        ce.History("h", _harness_history()), fakes.models(), _pricer(), options
    )
    assert row.error is None
    assert row.questions
    assert row.baseline_recall == 1.0
    # The summary and the receipt of the recorded history are not facts.
    assert not any(q.fact == "Compacted 4" for q in row.questions)
