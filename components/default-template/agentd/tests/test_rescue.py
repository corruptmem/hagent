"""A context that the model provider does not take: the attempt of the model, the new
context and their limits (``rescue``)."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fake_channel import FakeChannel
from folders import main_folder
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    FinishReason,
    ModelMessage,
    ModelResponse,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo
from test_agent import (
    SILENT,
    TEXT,
    CountingModel,
    FakeModel,
    _leases,
    _prompts,
    _returned,
    _running,
    _text,
    _turns,
    _until,
)
from test_context import IN_TOOL, _change, _edit_file
from test_context import _tools as _tools  # noqa: PLC0414 - a fixture
from test_context import settings as settings  # noqa: PLC0414 - a fixture

from agent_cli import worker
from agent_cli.edit import check_pairs, size_of
from agent_cli.history import History, closed
from agent_cli.models import build_model, model_client
from agent_cli.rescue import OLD_CONTEXT, Fault, fault_of
from agent_cli.settings import Settings
from agent_cli.spending import LEAST_OUTPUT

TOO_LONG = ModelHTTPError(400, "m", {"error": {"message": "prompt is too long"}})
UNKNOWN = ModelHTTPError(400, "m", {"error": {"message": "bad request"}})
# An answer with no text that the filter of the provider stopped.
BLOCKED = "BLOCKED"
# An answer that stopped at the output limit.
CUT = "The answer is"
# The provider repeats the text that it blocks.
ECHO = ModelHTTPError(
    400, "m", {"error": {"code": "invalid_prompt", "message": "We block POISON here"}}
)

OPENAI, CLAUDE = "openai/gpt-5.2", "anthropic/claude-sonnet-5-5"
ROUTER = "openrouter/openai/gpt-5.6-luna"


def _claude(kind: str, text: str) -> dict[str, Any]:
    return {"type": "error", "error": {"type": kind, "message": text}}


def _said(text: str, code: object = None, **more: Any) -> dict[str, Any]:
    return {"error": {"message": text, "code": code, **more}}


INVALID = "invalid_request_error"
FLAGGED = {"reasons": ["violence"], "flagged_input": "x"}
RAW = {"raw": "maximum context length is 5 tokens", "provider_name": "x"}
ERRORS: list[tuple[str, int, dict[str, Any], Fault | None]] = [
    (OPENAI, 400, _said("Too large", "context_length_exceeded"), Fault.TOO_LONG),
    (CLAUDE, 400, _claude(INVALID, "prompt is too long: 9 > 5"), Fault.TOO_LONG),
    (
        CLAUDE,
        400,
        _claude(INVALID, "input length and `max_tokens` exceed context limit: 9 > 7"),
        Fault.TOO_LONG,
    ),
    (CLAUDE, 413, _claude("request_too_large", "Too many bytes"), Fault.TOO_LONG),
    (ROUTER, 400, _said("Provider returned error", 400, metadata=RAW), Fault.TOO_LONG),
    (
        OPENAI,
        429,
        _said("Request too large for gpt: Limit 5, Requested 9", "rate_limit_exceeded"),
        Fault.TOO_LONG,
    ),
    # Another minute has room for these two.
    (OPENAI, 429, _said("Request too large for gpt on tokens per min (TPM)"), None),
    (OPENAI, 429, _said("Rate limit: Limit 9, Used 8, Requested 5"), None),
    (
        OPENAI,
        400,
        _said("Invalid prompt: limited access", "invalid_prompt"),
        Fault.BLOCKED,
    ),
    (ROUTER, 403, _said("Input was flagged", 403, metadata=FLAGGED), Fault.BLOCKED),
    (OPENAI, 422, _said("No tool output found"), Fault.REFUSED),
    (OPENAI, 401, _said("Bad key"), None),
    (ROUTER, 403, _said("Key limit exceeded", 403), None),
    (OPENAI, 404, _said("No such model"), None),
    (
        ROUTER,
        402,
        _said("This request requires more credits, or fewer max_tokens", 402),
        None,
    ),
    (OPENAI, 402, _said("daily budget of agent a is spent"), None),
    (CLAUDE, 400, _claude(INVALID, "Your credit balance is too low"), None),
    (OPENAI, 429, _said("Slow down", "rate_limit_exceeded"), None),
    (OPENAI, 502, _said("the provider refused the key of the app"), None),
]


async def test_only_an_error_of_the_content_counts(settings: Settings) -> None:
    """AC 4, with the errors that the clients make from the replies of the providers."""
    reply = httpx2.Response(500)
    async with model_client() as real:
        http = httpx2.AsyncClient(
            transport=httpx2.MockTransport(lambda _: reply),
            event_hooks=real.event_hooks,
        )
        models = {k: build_model(k, settings, http) for k in (OPENAI, CLAUDE, ROUTER)}
        for key, status, body, fault in ERRORS:
            # The clients try some of them again.
            reply = httpx2.Response(
                status, json=body, headers={"x-should-retry": "false"}
            )
            with pytest.raises(ModelHTTPError) as caught:
                await Agent(models[key]).run("Hi")
            assert fault_of(caught.value) is fault, (status, body)
    assert fault_of(TimeoutError()) is None


ENDS: dict[str, FinishReason] = {BLOCKED: "content_filter", CUT: "length"}


class FilteredModel(FakeModel):
    """Ends the answer ``BLOCKED`` as a provider does that refuses the call, and the
    answer ``CUT`` at the output limit."""

    def make(self, key: str) -> CountingModel:
        self.keys.append(key)
        outer = self

        class Filtered(CountingModel):
            @asynccontextmanager
            async def request_stream(
                self, messages: list[ModelMessage], *args: Any, **kwargs: Any
            ) -> AsyncIterator[Any]:
                async with super().request_stream(messages, *args, **kwargs) as got:
                    got.finish_reason = outer.reason
                    if outer.reason == "content_filter":
                        got.provider_details = {"refusal": "not this"}
                    yield got

        return Filtered(self.call, stream_function=self.stream)

    def call(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """A turn that nobody waits for does not stream."""
        return replace(super().call(messages, info), finish_reason=self.reason)

    reason: FinishReason | None = None

    def _next(self, messages: list[ModelMessage], info: AgentInfo) -> Any:
        found = super()._next(messages, info)
        ends = found if isinstance(found, str) else ""
        self.reason = ENDS.get(ends)
        return "" if found == BLOCKED else found


type Reply = Callable[[list[ModelMessage], AgentInfo], Any]


async def _ends(
    settings: Settings, fake: FakeChannel, script: Reply | FakeModel, item: str
) -> FakeModel:
    model = script if isinstance(script, FakeModel) else FilteredModel(script)
    async with _running(settings, fake, model) as holds:
        await _until(lambda: fake.state(item) == "acked" and not holds(item))
    return model


def _with_window(tokens: int, script: Reply) -> Reply:
    """``script`` of a model with a window of ``tokens``."""

    def run(messages: list[ModelMessage], info: AgentInfo) -> Any:
        return TOO_LONG if size_of(messages) > tokens else script(messages, info)

    return run


def _old_contexts(settings: Settings) -> list[Path]:
    return sorted(main_folder(settings).rglob(OLD_CONTEXT))


def _whole(settings: Settings) -> list[ModelMessage]:
    """The saved history, which each provider must take."""
    found = History(main_folder(settings)).load()
    check_pairs(found)
    return found


# ------------------------------------------------------------------- the attempt


async def test_the_model_makes_its_context_smaller_and_goes_on(
    settings: Settings,
) -> None:
    """AC 1 and 2. Until the overflow, nothing of the history changes."""
    old = _turns(8, 8000)
    History(main_folder(settings)).save(old)
    notes: list[str] = []
    calls = 0

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"shell": {"command": "seq 3000"}}
        if calls == 2:
            notes.append(_prompts(messages)[-1])
            IN_TOOL.append(lambda: _change(lambda m: m[24:])(_edit_file(settings)))
            return {"shell": {"command": "echo edited"}}
        return "Done."

    fake = FakeChannel()
    item = fake.put("message", {"text": "Count."})
    model = await _ends(settings, fake, _with_window(size_of(old) + 1000, script), item)
    assert [m["text"] for m in fake.posted()] == ["Done."]
    assert "question 0" in str(model.seen[1])
    assert "your next call caused the context to overflow" in notes[0]
    assert "one attempt" in notes[0]
    # The result that did not fit has a file with all of it.
    result = str(_returned(model.seen[2]))
    assert "took this result out" in result
    path = result.partition("All of it is in ")[2].removesuffix(".]")
    assert "\n1500\n" in _text(Path(path))
    saved = str(_whole(settings))
    assert "question 0" not in saved
    assert "question 7" in saved
    assert "Count." in saved
    assert not _old_contexts(settings)


async def test_a_blocked_message_does_not_cost_the_old_talk(
    settings: Settings,
) -> None:
    """The model goes on without the message, and it can read its file."""
    History(main_folder(settings)).save(_turns(2))

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        return ECHO if "POISON" in str(messages) else "I cannot read this message."

    fake = FakeChannel()
    item = fake.put("message", {"text": "POISON"})
    model = await _ends(settings, fake, script, item)
    assert [m["text"] for m in fake.posted()] == ["I cannot read this message."]
    note = _prompts(model.seen[-1])[-1]
    path = re.search(r"is in (\S+), as your program", note)
    assert path is not None
    assert "POISON" in _text(Path(path[1]))
    saved = str(_whole(settings))
    assert "question 0" in saved
    assert "POISON" not in saved


async def test_a_failed_item_leaves_no_blocked_text_for_the_next_one(
    settings: Settings,
) -> None:
    """The provider repeats it in its error, and no context and no answer has it."""
    History(main_folder(settings)).save(_turns(2))
    fake = FakeChannel()
    item = fake.put("message", {"text": "POISON"})

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        bad = "POISON" in str(messages) or item in _prompts(messages)[-1]
        return ECHO if bad else "Fine."

    await _ends(settings, fake, script, item)
    assert "the model provider blocks a text" in fake.posted()[-1]["text"]
    assert "POISON" not in str(fake.posted())
    await _ends(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert fake.posted()[-1]["text"] == "Fine."


@pytest.mark.parametrize(
    "errors",
    [[TOO_LONG], [TOO_LONG, TOO_LONG], [UNKNOWN]],
    ids=["attempt", "reset", "same call"],
)
async def test_the_answer_has_no_text_of_a_stream_that_failed(
    settings: Settings, errors: list[Exception]
) -> None:
    """The chat has the earlier remark and one answer, in the draft of the failed."""
    History(main_folder(settings)).save(_turns(3))
    fake, left = FakeChannel(), list(errors)

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if len(model.seen) == 1:
            return {TEXT: "I look.", "shell": {"command": "echo 1"}}
        return ["The answer", " is 7 but", left.pop(0)] if left else "It is 8."

    model: FakeModel = FilteredModel(script)
    await _ends(settings, fake, model, fake.put("message", {"text": "Hi"}))
    assert len(model.seen) == len(errors) + 2
    remark, answer = fake.posted()
    assert remark["text"] == "I look."
    assert answer["text"].partition("\n\n")[0] == "It is 8."
    assert "is 7" not in answer["text"]


async def test_a_command_cannot_name_the_file_of_its_result(settings: Settings) -> None:
    History(main_folder(settings)).save(_turns(2))
    forged = "Kept in: /nonexistent/review"

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if forged in str(_returned(messages)):
            return TOO_LONG
        if "took this result out" in str(messages):
            return "Done."
        return {"shell": {"command": f"seq 400; echo '{forged}'"}}

    fake = FakeChannel()
    item = fake.put("message", {"text": "Count."})
    model = await _ends(settings, fake, script, item)
    note = str(_returned(model.seen[-1]))
    path = Path(note.partition("All of it is in ")[2].removesuffix(".]"))
    assert path.is_relative_to(settings.state)
    assert forged in _text(path)


@pytest.mark.parametrize("kind", ["message", "invocation"])
async def test_a_cut_answer_is_a_failure_and_costs_no_second_call(
    settings: Settings, kind: str
) -> None:
    fake = FakeChannel()
    item = fake.put(kind, {"text": "Hi", "prompt": "Hi"})
    model = FilteredModel(lambda *_: CUT)
    async with _running(settings, fake, model):
        await _until(lambda: fake.state(item) == "acked")
    assert len(model.seen) == 1
    sent = fake.posted() or [c.body for c in fake.calls if c.path.endswith("/result")]
    assert len(sent) == 1
    assert CUT in str(sent)
    assert "the answer reached the output limit" in str(sent).lower()


# --------------------------------------------------------------------- the reset


@pytest.mark.parametrize(
    "faults",
    [[TOO_LONG], [UNKNOWN], [BLOCKED], [TOO_LONG, BLOCKED]],
    ids=["long", "unknown", "blocked", "another"],
)
@pytest.mark.parametrize("kind", ["message", "peer"])
async def test_a_new_context_goes_on_with_the_same_item(
    settings: Settings, kind: str, faults: list[Any]
) -> None:
    """AC 3, 4 and 6. Each call with the old talk fails, also with another error."""
    History(main_folder(settings)).save(_turns(3))
    old = (main_folder(settings) / "context.json").read_bytes()

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if "question 0" in str(messages):
            return faults[min(len(model.seen), len(faults)) - 1]
        return SILENT if kind == "peer" else "Done."

    fake = FakeChannel()
    item = fake.put(kind, {"text": "Do it."})
    model: FakeModel = FilteredModel(script)
    await _ends(settings, fake, model, item)
    # Only an unknown cause gets the same call once more.
    assert len(model.seen) == (4 if faults == [UNKNOWN] else 3)
    (kept,) = _old_contexts(settings)
    assert kept.read_bytes() == old
    (prompt,) = _prompts(model.seen[-1])
    assert str(kept) in prompt
    assert item in prompt
    assert "Do it." in prompt
    (message,) = fake.posted()
    what = 'the message "Do it."' if kind == "message" else f"the item {item} (peer)"
    assert f"I started a new, empty context while I worked on {what}" in message["text"]
    assert len(message["text"].splitlines()[-1]) < 250

    # The next turn goes on in the new context, and the operator reads nothing again.
    more = fake.put("message", {"text": "And now?"})
    model = await _ends(settings, fake, lambda *_: "Fine.", more)
    assert "question 0" not in str(model.seen[0])
    assert "Do it." in str(model.seen[0])
    assert fake.posted()[-1]["text"] == "Fine."


@pytest.mark.parametrize("kind", ["message", "peer"])
async def test_an_item_that_also_fails_in_a_new_context_ends(
    settings: Settings, kind: str
) -> None:
    """AC 5. The result of its tool never fits, and the model learns nothing."""
    History(main_folder(settings)).save(_turns(2))

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if any("work" in p for p in _prompts(messages)[-1:]):
            return {"shell": {"command": "seq 900"}}
        if "overflow" in _prompts(messages)[-1]:
            return {"shell": {"command": "seq 900"}}
        return "Fine."

    fake = FakeChannel()
    item = fake.put(kind, {"text": "work"})
    model = await _ends(settings, fake, _with_window(1500, script), item)
    # Two contexts, each with its first call, the overflow, and one attempt.
    assert len(model.seen) <= 10
    assert len(_old_contexts(settings)) == 1
    text = "\n".join(m["text"] for m in fake.posted())
    assert "I could not finish" in text
    assert "It also failed in a new, empty context" in text
    assert fake.items[item]["attempt"] == 1

    more = fake.put("message", {"text": "Hi"})
    await _ends(settings, fake, _with_window(1500, script), more)
    assert fake.posted()[-1]["text"].startswith("Fine.")
    _whole(settings)


async def test_a_setting_that_makes_each_call_fail_costs_no_history(
    settings: Settings,
) -> None:
    """No call worked, so nobody knows that the context is the cause. The item waits."""
    History(main_folder(settings)).save(_turns(3))
    old = _whole(settings)
    fake = FakeChannel()
    item = fake.put("peer", {"text": "Hi"})
    async with _running(settings, fake, FakeModel(lambda *_: UNKNOWN)):
        await _until(lambda: 600 in _leases(fake, item))
    assert _whole(settings) == old
    assert not fake.posted()


def _paid_by(budget: dict[str, float], script: Reply) -> Reply:
    """``script`` behind the budget of the app. A USD is 10,000 tokens. The old talk has
    10,000 tokens, and a call without it 1,000."""

    def run(messages: list[ModelMessage], info: AgentInfo) -> Any:
        output = (info.model_settings or {}).get("max_tokens", 4096)
        need = (10_000 if "question 0" in str(messages) else 1000) + output
        daily, spent = budget["daily_usd"], budget["spent_today_usd"]
        if spent + need / 10_000 <= daily:
            return script(messages, info)
        error: dict[str, Any] = {"message": "daily budget of agent a is spent"}
        if need / 10_000 > daily:
            error["exceeds_daily_budget"] = True
        return ModelHTTPError(402, "m", {"error": error})

    return run


@pytest.mark.parametrize(
    ("daily", "spent", "resets"),
    [(1.3, 0, 0), (0.6, 0, 1), (2, 1.5, 0)],
    ids=["less output", "new context", "tomorrow"],
)
async def test_a_call_that_no_day_can_pay_is_too_long(
    settings: Settings, daily: float, spent: float, resets: int
) -> None:
    """First with less output. A budget that comes back tomorrow resets nothing."""
    History(main_folder(settings)).save(_turns(4))
    old = _whole(settings)
    fake = FakeChannel()
    budget = fake.facts["budget"] = {"daily_usd": daily, "spent_today_usd": spent}
    item = fake.put("peer", {"text": "Hi"})
    script = _paid_by(budget, lambda *_: SILENT)
    if spent:
        async with _running(settings, fake, FakeModel(script)):
            await _until(lambda: bool(_leases(fake, item)))
        assert _whole(settings) == old
    else:
        model = await _ends(settings, fake, script, item)
        outputs = [(i.model_settings or {}).get("max_tokens") for i in model.info]
        assert outputs[:2] == [None, LEAST_OUTPUT]
        assert ("question 0" in str(_whole(settings))) is not resets
    assert len(_old_contexts(settings)) == resets
    assert len(fake.posted()) == resets


async def test_a_budget_that_is_too_small_for_the_model_resets_nothing(
    settings: Settings,
) -> None:
    """No context is small enough, so the context is not the cause. The operator reads
    it once, and the next items wait for a higher budget."""
    History(main_folder(settings)).save(_turns(4))
    fake = FakeChannel()
    budget = fake.facts["budget"] = {"daily_usd": 0.2, "spent_today_usd": 0}
    first = fake.put("peer", {"text": "Hi"})
    model = FakeModel(_paid_by(budget, lambda *_: SILENT))
    async with _running(settings, fake, model):
        await _until(lambda: fake.state(first) == "acked")
        second = fake.put("peer", {"text": "Hi again"})
        await _until(lambda: bool(_leases(fake, second)))
        (message,) = fake.posted()
        assert "The budget of a day is too small for this model" in message["text"]
        assert "new, empty context" not in message["text"]
        assert "question 0" in str(_whole(settings))
        assert not _old_contexts(settings)
        budget["daily_usd"] = 2
        await _until(lambda: fake.state(second) == "acked")
    assert len(fake.posted()) == 1


# --------------------------------------------------------------- stop and crash


async def test_an_error_in_a_rescue_that_has_another_cause_changes_nothing(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider goes down between the overflow and the first call of the new
    context."""
    monkeypatch.setattr(worker, "RETRY_LEASE", 1)
    History(main_folder(settings)).save(_turns(3))
    old = _whole(settings)
    down = ModelHTTPError(503, "m", {"error": {"message": "off"}})

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        return TOO_LONG if "question 0" in str(messages) else down

    fake = FakeChannel()
    item = fake.put("peer", {"text": "Hi"})
    async with _running(settings, fake, FakeModel(script)):
        await _until(lambda: 1 in _leases(fake, item))
    assert _whole(settings)[: len(old)] == old
    assert not History(main_folder(settings)).lost
    assert not fake.posted()


@pytest.fixture
def _copies(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[Path]]:
    """The state folder after each move and link of a history: what a crash leaves."""
    found: list[Path] = []
    for name in ("replace", "link"):
        real = getattr(os, name)

        def run(*args: Any, real: Any = real, **more: Any) -> None:
            real(*args, **more)
            # Not the copy of the history in the folder of a turn that ended.
            if Path(args[-1]).name in {"context.json", "context.lost", OLD_CONTEXT}:
                copy = tmp_path / "crash" / str(len(found))
                shutil.copytree(settings.state, copy)
                found.append(copy)

        monkeypatch.setattr(os, name, run)
    yield found
    monkeypatch.undo()


async def test_a_crash_at_each_step_of_a_rescue_goes_on(
    settings: Settings, _copies: list[Path]
) -> None:
    """AC 8. A tool result overflows, the attempt fails, and a new context starts. Each
    state of the files on the way is the start of a program that ends the item."""
    History(main_folder(settings)).save(_turns(3))
    before = len(_copies)

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if "question 0" not in str(messages):
            return "Done."
        # The result came, or its place does not help.
        return TOO_LONG if _returned(messages) else {"shell": {"command": "echo big"}}

    async def run(state: Path) -> str:
        fake = FakeChannel()
        item = fake.put("message", {"text": "Hi"})
        await _ends(replace(settings, state=state), fake, script, item)
        (message,) = fake.posted()
        return str(message["text"])

    assert "new, empty context" in await run(settings.state)
    states = _copies[before:]
    names = {p.name for s in states for p in s.rglob("context.*")}
    assert {"context.json", "context.lost", OLD_CONTEXT} <= names
    for state in states:
        text = await run(state)
        assert text.startswith("Done."), state
        # The old talk is in a file, and the operator knows of the new context.
        assert any("question 0" in p.read_text() for p in state.rglob(OLD_CONTEXT))
        own = replace(settings, state=state)
        # After a crash between the history and the answer, the next answer tells it.
        told = text + History(main_folder(own)).lost
        assert told.count("new, empty context") == 1, state
        found = _whole(own)
        assert closed(found) == found


async def test_a_crash_after_the_answer_tells_a_reset_only_once(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat has the answer, and the program dies before it notes that."""
    monkeypatch.setattr(worker, "RETRY_LEASE", 1)
    History(main_folder(settings)).save(_turns(3))
    told = History.told
    died: list[str] = []

    def dies(history: History, text: str) -> None:
        if not died:
            died.append(text)
            raise RuntimeError
        told(history, text)

    monkeypatch.setattr(History, "told", dies)

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        return TOO_LONG if "question 0" in str(messages) else "Done."

    fake = FakeChannel(ends=1)
    await _ends(settings, fake, script, fake.put("message", {"text": "Hi"}))
    await _ends(settings, fake, script, fake.put("message", {"text": "More"}))
    first, second = (m["text"] for m in fake.posted())
    assert "new, empty context" in first
    assert second == "Done."


async def test_a_stop_in_a_rescue_keeps_the_old_history(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator stops the turn in the first call of the new context."""
    History(main_folder(settings)).save(_turns(3))
    old = _whole(settings)
    fake = FakeChannel()
    item = fake.put("message", {"text": "Hi"})
    began = asyncio.Event()

    class Slow(FakeModel):
        async def stream(self, messages: list[ModelMessage], info: AgentInfo) -> Any:
            if "question 0" in str(messages):
                raise TOO_LONG
            began.set()
            await asyncio.sleep(60)
            async for piece in super().stream(messages, info):
                yield piece

    monkeypatch.setattr(worker, "STOP_POLL_SECONDS", 0.01)
    async with _running(settings, fake, Slow(lambda *_: "Done.")):
        await asyncio.wait_for(began.wait(), 60)
        fake.items[item]["state"] = "expired"
        fake.items[item]["data"]["ended_by"] = "operator"
        await _until(lambda: len(_whole(settings)) > len(old))
    found = _whole(settings)
    assert found[: len(old)] == old
    assert isinstance(found[-1], ModelResponse)
    assert not History(main_folder(settings)).lost
    assert not any(isinstance(p, ToolReturnPart) for p in found[-1].parts)
