"""Tests of the early collapse of tool results in a turn (task-48).

A fake provider (a Pydantic AI ``FunctionModel``) records the messages of
each model request. The tests check the prefix property, the compact form,
the trace and the token use. No test calls a provider or a live HA
instance.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import ModelRef
from hagent_app.pipeline.turns import TurnHistory, TurnInput, TurnResult, TurnRunner
from hagent_app.pipeline.turns.collapse import (
    HEAD_CHARS,
    CollapsedResult,
    CollapseLedger,
    compact_form,
)
from hagent_app.pipeline.turns.runner import PLACEHOLDER, model_tool_name
from hagent_app.pipeline.turns.tool_results import ReducedResult
from hagent_app.providers.breakpoints import collapse_unverified, moving_breakpoint
from helpers.providers_env import ProvidersEnv
from helpers.tools import Harness, harness
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.wrapper import WrapperModel
from test_tool_results import ROWS, make_agent, make_runner, returns
from test_turns import NOW, Call, Models, Reply, Script, text, tool

COLLAPSED = "[Earlier tool result, collapsed by the runtime."


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


def serve_rows(h: Harness, rows: int = 40) -> None:
    """``knowledge.read`` returns a different table of ``rows`` rows per path."""

    async def read(
        store_id: str, path: str, section: str | None, *, full: bool = False
    ) -> Any:
        return {
            "path": path,
            "rows": [{"day": d, "value": d * 1.5, "path": path} for d in range(rows)],
        }

    h.knowledge.read = read  # type: ignore[method-assign]


def read(agent: Agent, call_id: str, path: str) -> Reply:
    assert agent.private_store is not None
    return tool(
        "knowledge.read", {"store_id": agent.private_store.id, "path": path}, call_id
    )


def reads(agent: Agent, steps: int) -> list[Reply]:
    return [read(agent, f"c{i}", f"file-{i}.md") for i in range(1, steps + 1)]


def dumped(message: ModelMessage) -> bytes:
    return ModelMessagesTypeAdapter.dump_json([message])


def bodies(chat: Script) -> list[list[bytes]]:
    """The serialised messages of each request, one item per message."""
    return [[dumped(m) for m in call.messages] for call in chat.calls]


async def run(
    h: Harness, agent: Agent, chat: Script, summary: Script | None = None, **config: Any
) -> TurnResult:
    result = await make_runner(h, Models(chat, summary), **config).run_turn(
        agent, TurnInput("invoke", now=NOW)
    )
    assert result.ok, result.error
    return result


def provider_messages(call: Call) -> list[tuple[str, str]]:
    """The messages of one request as a provider receives them: role, text.

    The instructions go once at the start as a system message, then each
    message in order. The serialised Pydantic AI messages are not used: each
    ``ModelRequest`` there repeats the instructions and holds timestamps.
    """
    last = call.messages[-1]
    out = (
        [("system", last.instructions or "")] if isinstance(last, ModelRequest) else []
    )
    for message in call.messages:
        chunks: list[str] = []
        role = "assistant" if isinstance(message, ModelResponse) else "user"
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                chunks.append(f"call {part.tool_name} {part.args_as_json_str()}")
            elif isinstance(part, ToolReturnPart):
                role = "tool"
                chunks.append(f"result {part.tool_name} {part.model_response_str()}")
            else:
                content = getattr(part, "content", "")
                if not isinstance(content, str):
                    content = str([str(c) for c in content])
                chunks.append(f"{part.part_kind} {content}")
        out.append((role, "\n".join(chunks) + "\n"))
    return out


def simulated_cache(chat: Script) -> dict[str, int]:
    """Characters sent, read from and written to an any-prefix cache.

    The fake cache keeps the previous request. The longest common prefix of
    the request with the previous request counts as read; the rest counts
    as written. OpenAI documented this model before its explicit
    breakpoints.
    """
    sent = read_chars = written = 0
    previous = ""
    for call in chat.calls:
        body = "".join(text for _, text in provider_messages(call))
        prefix = next(
            (i for i, (a, b) in enumerate(zip(previous, body, strict=False)) if a != b),
            min(len(previous), len(body)),
        )
        sent += len(body)
        read_chars += prefix
        written += len(body) - prefix
        previous = body
    return {"sent": sent, "read": read_chars, "written": written}


def anthropic_cache(chat: Script, keep: int | None) -> dict[str, int]:
    """Characters read, written and uncached with breakpoint-only matching.

    The fake Anthropic cache writes an entry at each breakpoint of a
    request: after the instructions, after the history message, and the
    moving breakpoint. ``keep`` ``None`` puts the moving breakpoint on the
    last message (the Pydantic AI placement); a number uses the placement
    of ``providers/breakpoints.py``. A request reads the longest stored
    entry that is a prefix of it up to its last breakpoint, writes the rest
    up to that breakpoint, and sends the part after it uncached. ``cost``
    weighs reads 0.1, writes 1.25 and uncached input 1.
    """
    entries: dict[int, set[int]] = {}
    out = {"read": 0, "written": 0, "uncached": 0}
    for call in chat.calls:
        messages = provider_messages(call)
        ends = list(itertools.accumulate(len(text) for _, text in messages))
        body = "".join(text for _, text in messages)
        points = {ends[0], ends[1]}
        target = (
            None
            if keep is None
            else moving_breakpoint([{"role": r} for r, _ in messages], keep)
        )
        points.add(ends[target] if target is not None else ends[-1])
        last = max(points)
        read = max(
            (
                size
                for size in sorted(entries, reverse=True)
                if size <= last and hash(body[:size]) in entries[size]
            ),
            default=0,
        )
        for point in points:
            entries.setdefault(point, set()).add(hash(body[:point]))
        out["read"] += read
        out["written"] += last - read
        out["uncached"] += len(body) - last
    out["cost"] = int(out["read"] * 0.1 + out["written"] * 1.25 + out["uncached"])
    return out


# ------------------------------------------------- AC1: the prefix property


async def test_each_request_is_a_byte_identical_prefix_of_the_next(
    h: Harness,
) -> None:
    agent = await make_agent(h)
    serve_rows(h)
    steps = 6
    chat = Script(replies=[*reads(agent, steps), text("done")])
    await run(h, agent, chat)
    seen = bodies(chat)
    assert len(seen) == steps + 1
    for n in range(len(seen) - 1):
        now, after = seen[n], seen[n + 1]
        # Request n+1 adds one response and one result.
        assert len(after) == len(now) + 2
        # Everything before the newest step of request n is unchanged.
        assert after[: len(now) - 1] == now[:-1]
    for n in range(1, len(seen) - 1):
        # The result of request n collapses in request n+1 and stays fixed.
        slot = len(seen[n]) - 1
        assert seen[n + 1][slot] != seen[n][slot]
        if n + 2 < len(seen):
            assert seen[n + 2][slot] == seen[n + 1][slot]
    # The newest result is in full, every earlier one is collapsed.
    last = returns(chat.calls[-1])
    assert not last[-1].startswith(COLLAPSED)
    assert json.loads(last[-1])["ok"] is True
    assert all(r.startswith(COLLAPSED) for r in last[:-1])


async def test_each_result_goes_in_full_to_the_next_request(h: Harness) -> None:
    agent = await make_agent(h)
    serve_rows(h)
    chat = Script(replies=[*reads(agent, 3), text("done")])
    await run(h, agent, chat)
    for n in range(1, 4):
        newest = returns(chat.calls[n])[-1]
        assert json.loads(newest)["data"]["path"] == f"file-{n}.md"


async def test_collapse_off_restores_todays_behaviour(h: Harness) -> None:
    agent = await make_agent(h, tool_results__collapse=False)
    serve_rows(h)
    chat = Script(replies=[*reads(agent, 4), text("done")])
    result = await run(h, agent, chat)
    seen = bodies(chat)
    for n in range(len(seen) - 1):
        # Each request strictly extends the request before it.
        assert seen[n + 1][: len(seen[n])] == seen[n]
    assert not any(r.startswith(COLLAPSED) for r in returns(chat.calls[-1]))
    record = await TurnHistory(h.db).get(result.turn_id)
    assert record is not None
    assert not [c for c in record.compactions if c.detail.get("strategy")]


async def test_parallel_results_stay_in_full_on_their_first_request(
    h: Harness,
) -> None:
    agent = await make_agent(h)
    serve_rows(h)
    assert agent.private_store is not None
    store = agent.private_store.id

    def parallel(_call: Call) -> ModelResponse:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    model_tool_name("knowledge.read"),
                    {"store_id": store, "path": f"p-{i}.md"},
                    tool_call_id=f"p{i}",
                )
                for i in range(3)
            ]
        )

    chat = Script(replies=[parallel, read(agent, "c9", "last.md"), text("done")])
    await run(h, agent, chat)
    first = returns(chat.calls[1])
    assert len(first) == 3
    assert not any(r.startswith(COLLAPSED) for r in first)
    second = returns(chat.calls[2])
    assert [r.startswith(COLLAPSED) for r in second] == [True, True, True, False]


async def test_keep_full_keeps_more_results_and_each_collapses_once(
    h: Harness,
) -> None:
    agent = await make_agent(h, tool_results__keep_full=2)
    serve_rows(h)
    chat = Script(replies=[*reads(agent, 5), text("done")])
    await run(h, agent, chat)
    last = returns(chat.calls[-1])
    assert [r.startswith(COLLAPSED) for r in last] == [True, True, True, False, False]
    seen = bodies(chat)
    for n in range(len(seen) - 1):
        # A slot changes at most once: full, then the fixed compact form.
        for slot in range(len(seen[n])):
            later = [s[slot] for s in seen[n:]]
            changes = sum(1 for a, b in itertools.pairwise(later) if a != b)
            assert changes <= 1


# ------------------------------------------------- AC2: the compact form


async def test_compact_form_keeps_tool_arguments_status_and_head(h: Harness) -> None:
    agent = await make_agent(h)
    serve_rows(h)
    chat = Script(replies=[*reads(agent, 2), text("done")])
    await run(h, agent, chat)
    compact = returns(chat.calls[2])[0]
    assert compact.startswith(COLLAPSED)
    assert 'Tool: "knowledge.read"' in compact
    assert '"path":"file-1.md"' in compact
    assert "Status: ok." in compact
    assert "Only the start is kept.]" in compact
    full = returns(chat.calls[1])[0]
    assert f"The full result has {len(full)} characters." in compact
    assert full[:100] in compact
    assert len(compact) < len(full)


async def test_short_failed_call_stays_as_it_is(h: Harness) -> None:
    agent = await make_agent(h)
    serve_rows(h)
    chat = Script(
        replies=[
            tool("knowledge.read", {"store_id": "missing", "path": "x"}, "c1"),
            read(agent, "c2", "file.md"),
            text("done"),
        ]
    )
    await run(h, agent, chat)
    full = returns(chat.calls[1])[0]
    assert json.loads(full)["ok"] is False
    # A short error is shorter than its compact form: it stays as it is.
    assert returns(chat.calls[2])[0] == full


def test_compact_form_of_a_failed_call_keeps_its_error_code() -> None:
    content = json.dumps(
        {"ok": False, "error": {"code": "not_found", "message": "m" * 2_000}}
    )
    form = compact_form(
        tool="t.read", arguments="{}", content=content, reduced=None, read_hint=None
    )
    assert 'Status: error "not_found".' in form
    assert len(form) < len(content)


def serve_big(h: Harness) -> None:
    """``big.md`` is a large table; every other path is small."""

    async def big(
        store_id: str, path: str, section: str | None, *, full: bool = False
    ) -> Any:
        return {"rows": ROWS} if path == "big.md" else {"small": path}

    h.knowledge.read = big  # type: ignore[method-assign]


async def test_summarised_result_keeps_its_short_form(h: Harness) -> None:
    agent = await make_agent(h)
    serve_big(h)
    summary = Script(default=text("SUMMARY OF THE ROWS"))
    chat = Script(
        replies=[read(agent, "c1", "big.md"), read(agent, "c2", "s.md"), text("ok")]
    )
    await run(h, agent, chat, summary)
    reduced = returns(chat.calls[1])[0]
    assert reduced.startswith("[Large tool result.")
    # The summary text with its file path is already short. The compact form
    # would not be shorter, so the result stays byte-identical.
    assert returns(chat.calls[2])[0] == reduced


async def test_large_result_collapses_to_its_file_and_can_be_read_again(
    h: Harness,
) -> None:
    # Without summaries, a large result gives the start and the end up to
    # the hard limit, and the result file.
    agent = await make_agent(h, tool_results__summaries=False)
    serve_big(h)
    paths: list[str] = []

    def read_back(call: Call) -> ModelResponse:
        compact = returns(call)[0]
        assert compact.startswith(COLLAPSED)
        [path] = re.findall(r'workspace__read\(path="([^"]+)"', compact)
        paths.append(path)
        return tool("workspace.read", {"path": path, "max_bytes": 3_000}, "c3")(call)

    chat = Script(
        replies=[read(agent, "c1", "big.md"), read(agent, "c2", "s.md"), read_back]
    )
    chat.default = text("done")
    result = await run(h, agent, chat)
    reduced = returns(chat.calls[1])[0]
    compact = returns(chat.calls[2])[0]
    assert len(reduced) > 7_000
    assert len(compact) < 1_500
    assert f"The full result is in the workspace file {json.dumps(paths[0])}." in (
        compact
    )
    assert "Read it with workspace__read" in compact
    assert "Status: ok." in compact
    # AC5: the model reads the collapsed result again through workspace.read.
    back = json.loads(returns(chat.calls[3])[-1])
    assert back["ok"] is True
    assert back["data"]["path"] == paths[0]
    assert '"rows"' in back["data"]["content"]
    record = await TurnHistory(h.db).get(result.turn_id)
    assert record is not None
    assert record.tool_call_records[2].tool == "workspace.read"
    assert record.tool_call_records[2].ok


def test_compact_form_is_deterministic_and_bounded() -> None:
    content = json.dumps({"ok": True, "data": "x" * 5_000})
    first = compact_form(
        tool="t.read",
        arguments='{"a":1}',
        content=content,
        reduced=None,
        read_hint=None,
    )
    second = compact_form(
        tool="t.read",
        arguments='{"a":1}',
        content=content,
        reduced=None,
        read_hint=None,
    )
    assert first == second
    head = first.split("Start of the result:\n", 1)[1]
    assert len(head) == HEAD_CHARS
    reduced = ReducedResult(
        text="[Large tool result...]",
        chars=99_000,
        path="tool-results/t/x.json",
        summary="Summary.\nSUMMARY-0\nshort\nSUMMARY-0",
        head="{",
        error_code=None,
        failed=False,
    )
    form = compact_form(
        tool="t.read",
        arguments="{}",
        content=reduced.text,
        reduced=reduced,
        read_hint="Read it with workspace__read.",
    )
    assert reduced.summary is not None
    assert form.endswith(reduced.summary)
    assert 'workspace file "tool-results/t/x.json". Read it with' in form
    assert "99000 characters" in form


def test_restore_keeps_a_cleared_placeholder() -> None:
    ledger = CollapseLedger()
    ledger.decided[(1, 0)] = CollapsedResult("t", "FULL-A", "SHORT-A")
    ledger.decided[(1, 1)] = CollapsedResult("t", "FULL-B", "SHORT-B")
    request = ModelRequest(
        parts=[
            ToolReturnPart("t", "SHORT-A", tool_call_id="a"),
            ToolReturnPart("t", PLACEHOLDER, tool_call_id="b"),
        ]
    )
    messages: list[ModelMessage] = [ModelRequest.user_text_prompt("x"), request]
    out = ledger.restore(messages)
    parts = out[1].parts
    assert isinstance(parts[0], ToolReturnPart) and parts[0].content == "FULL-A"
    assert isinstance(parts[1], ToolReturnPart) and parts[1].content == PLACEHOLDER
    # The input is not changed.
    first = request.parts[0]
    assert isinstance(first, ToolReturnPart) and first.content == "SHORT-A"


# ------------------------------------------------- AC4: the trace


async def test_trace_and_read_turn_keep_the_full_results(h: Harness) -> None:
    agent = await make_agent(h)
    serve_rows(h)
    chat = Script(replies=[*reads(agent, 3), text("done")])
    result = await run(h, agent, chat)
    history = TurnHistory(h.db)
    record = await history.get(result.turn_id)
    assert record is not None
    # The tool call records hold the full results.
    paths = [c.result["data"]["path"] for c in record.tool_call_records]
    assert paths == ["file-1.md", "file-2.md", "file-3.md"]
    # The recorded messages hold the full results, not the compact forms.
    stored = [
        str(p.content)
        for m in ModelMessagesTypeAdapter.validate_python(record.messages)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    ]
    assert len(stored) == 3
    assert not any(s.startswith(COLLAPSED) for s in stored)
    assert [json.loads(s)["data"]["path"] for s in stored] == paths
    # The trace records the collapse.
    [entry] = [c for c in record.compactions if c.detail.get("strategy") == "collapse"]
    assert entry.kind == "in_turn"
    assert entry.detail["collapsed_tool_results"] == 2
    assert entry.detail["kept_chars"] < entry.detail["chars"]
    # The agent history entry (compaction across turns) has no compact form.
    epoch = await history.current_epoch(agent.id)
    assert epoch is not None
    entries = await history.entries(agent.id, epoch.epoch)
    assert entries and entries[-1].turn_id == result.turn_id
    assert COLLAPSED not in entries[-1].text
    # memory.read_turn reads the full results too.
    turn = await history.read_turn(agent.id, result.turn_id, full=True)
    assert turn is not None
    texts = json.dumps(turn)
    assert COLLAPSED not in texts
    assert "file-1.md" in texts


# ------------------------------------------------- AC5: the token use


@pytest.mark.parametrize("steps", [12, 80])
async def test_collapse_cuts_the_sent_tokens_of_a_long_turn(
    h: Harness, steps: int
) -> None:
    chats: dict[bool, Script] = {}
    tokens: dict[bool, int] = {}
    for collapse in (False, True):
        agent = await make_agent(
            h,
            tool_results__collapse=collapse,
            budget__max_tool_calls=500,
            budget__max_tokens=10_000_000,
        )
        # About 3,700 characters each: below the summary threshold.
        serve_rows(h, rows=70)
        chat = Script(replies=[*reads(agent, steps), text("done")])
        result = await run(h, agent, chat)
        chats[collapse] = chat
        tokens[collapse] = result.usage.input_tokens
    off, on = simulated_cache(chats[False]), simulated_cache(chats[True])
    print(f"any prefix, off: {off} input tokens {tokens[False]}")
    print(f"any prefix, on:  {on} input tokens {tokens[True]}")
    # The sent characters, the cache reads and the input tokens fall by
    # more than half.
    assert on["sent"] * 2 < off["sent"]
    assert tokens[True] * 2 < tokens[False]
    assert on["read"] * 2 < off["read"]
    # With any-prefix matching, the cache writes rise: each result is
    # written in full once, and its compact form once more.
    assert off["written"] < on["written"] < off["written"] * 1.3

    # Breakpoint-only matching (Anthropic through OpenRouter).
    base = anthropic_cache(chats[False], None)
    end = anthropic_cache(chats[True], None)
    moving = anthropic_cache(chats[True], 1)
    print(f"anthropic, off:                 {base}")
    print(f"anthropic, on, end breakpoint:  {end}")
    print(f"anthropic, on, moving breakpoint: {moving}")
    # With the breakpoint on the last message, no entry matches after a
    # collapse, and each request writes the whole turn again.
    assert end["written"] > base["written"] * 2
    # The moving breakpoint writes each compact form once and sends each
    # full result uncached once: the writes and the cost fall.
    assert moving["written"] * 2 < base["written"]
    # The saving grows with the turn: about a fifth at 12 steps, more than
    # half at 80.
    assert moving["cost"] < base["cost"] * (0.8 if steps < 40 else 0.5)


async def test_history_entry_is_the_same_with_and_without_collapse(
    h: Harness,
) -> None:
    texts: list[str] = []
    for collapse in (True, False):
        agent = await make_agent(h, tool_results__collapse=collapse)
        serve_rows(h)
        chat = Script(replies=[*reads(agent, 3), text("done")])
        result = await run(h, agent, chat)
        history = TurnHistory(h.db)
        epoch = await history.current_epoch(agent.id)
        assert epoch is not None
        [entry] = [
            e
            for e in await history.entries(agent.id, epoch.epoch)
            if e.turn_id == result.turn_id
        ]
        # The heading line holds the turn ID and the time.
        texts.append(entry.text.split("\n", 1)[1])
    assert texts[0] == texts[1]


# ------------------------------------------------- unverified cache forms


class TtlModel(WrapperModel):
    """A test chat model that reports the ``openai_ttl`` cache form."""

    cache_form = "openai_ttl"


class TtlModels(Models):
    def __call__(
        self, ref: ModelRef, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Model:
        model = super().__call__(ref, agent_id, cache_lifetime=cache_lifetime)
        return model if ref.model == "summary-model" else TtlModel(model)


@pytest.mark.parametrize("force", [False, True])
async def test_openai_ttl_form_skips_the_collapse_unless_forced(
    h: Harness, caplog: pytest.LogCaptureFixture, force: bool
) -> None:
    agent = await make_agent(h, tool_results__collapse_unverified_providers=force)
    serve_rows(h)
    caplog.set_level(logging.INFO, logger="hagent_app.pipeline.turns.runner")
    runner = make_runner(h, Models(Script()))
    for _ in range(2):
        chat = Script(replies=[*reads(agent, 3), text("done")])
        result = await runner.__class__(
            runner._executor,
            TurnHistory(h.db),
            TtlModels(chat),
        ).run_turn(agent, TurnInput("invoke", now=NOW))
        assert result.ok, result.error
        seen = bodies(chat)
        collapsed = any(r.startswith(COLLAPSED) for r in returns(chat.calls[-1]))
        if force:
            assert collapsed
        else:
            # The full history goes unchanged: each request extends the last.
            assert not collapsed
            for n in range(len(seen) - 1):
                assert seen[n + 1][: len(seen[n])] == seen[n]
    skipped = [r for r in caplog.records if "no early collapse" in r.getMessage()]
    assert len(skipped) == (0 if force else 2)


async def test_skipped_collapse_is_logged_once_per_agent(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    agent = await make_agent(h)
    serve_rows(h)
    caplog.set_level(logging.INFO, logger="hagent_app.pipeline.turns.runner")
    chat = Script(default=text("done"))
    runner = TurnRunner(lambda: h.executor, TurnHistory(h.db), TtlModels(chat))
    for _ in range(3):
        result = await runner.run_turn(agent, TurnInput("invoke", now=NOW))
        assert result.ok, result.error
    skipped = [r for r in caplog.records if "no early collapse" in r.getMessage()]
    assert len(skipped) == 1
    assert "openai_ttl" in skipped[0].getMessage()


@pytest.mark.parametrize(
    ("provider", "model", "verified"),
    [
        ("openrouter", "anthropic/claude-sonnet-4.6", True),
        ("openai", "gpt-5-mini", True),
        ("openrouter", "deepseek/deepseek-chat", True),
        ("openai", "gpt-6-luna", False),
        ("openrouter", "openai/gpt-5.6-sol", False),
        ("openrouter", "google/gemini-2.5-pro", False),
    ],
)
async def test_unverified_cache_forms_of_the_provider_models(
    providers_env: Callable[..., Awaitable[ProvidersEnv]],
    provider: str,
    model: str,
    verified: bool,
) -> None:
    env = await providers_env()
    chat = env.component.chat_model(
        provider,  # type: ignore[arg-type]
        model,
        agent_id="a1",
    )
    assert (collapse_unverified(chat) is None) == verified
