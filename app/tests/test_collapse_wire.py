"""Wire-level tests of the early collapse of tool results (task-48).

The provider adapters of the app (``ProvidersComponent.chat_model``) map a
collapsed turn to request bodies, and a fake provider records them. The
tests check the cache breakpoints of the OpenRouter Anthropic form and the
prefix of the OpenAI form. No test calls a provider.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from hagent_app.pipeline.turns.collapse import CollapseLedger, ToolResultCollapse
from hagent_app.providers.breakpoints import (
    collapse_keep,
    moving_breakpoint,
    previous_breakpoint,
)
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent, CachePoint, ModelRetry
from pydantic_ai.capabilities import Caching
from pydantic_ai.models._prompt_cache import LOOKBACK_SAFE_BLOCKS

StartEnv = Callable[..., Awaitable[ProvidersEnv]]
ANTHROPIC = "anthropic/claude-sonnet-4.6"
STEPS = 4
RESULT_CHARS = 3_000
# Usage that the fake provider reports, so the meter has values to record.
CACHE_READ = 1_000
CACHE_WRITE = 200
# The tool call that fails with a retry prompt (step 3 of a retry turn).
RETRY_CALL = 900


def look(i: int) -> str:
    """Return a long result. Call 900 asks the model to try again."""
    if i == RETRY_CALL:
        msg = "try again with another i"
        raise ModelRetry(msg)
    return f"result {i} " + "x" * RESULT_CHARS


def openrouter_reply(call: int | None, width: int = 1) -> Reply:
    body: dict[str, Any] = copy.deepcopy(fixture("chat-openrouter")["response"])
    body["provider"] = "Test"
    choice = body["choices"][0]
    if call is not None:
        choice["finish_reason"] = "tool_calls"
        choice["message"] = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": f"call_{call}_{k}",
                    "type": "function",
                    "function": {
                        "name": "look",
                        "arguments": json.dumps({"i": call * 100 + k}),
                    },
                }
                for k in range(width)
            ],
        }
    details = body["usage"]["prompt_tokens_details"]
    details["cached_tokens"] = CACHE_READ
    details["cache_write_tokens"] = CACHE_WRITE
    body["usage"]["prompt_tokens"] = 5_000
    return Reply(json_body=body)


def openai_reply(call: int | None) -> Reply:
    body: dict[str, Any] = copy.deepcopy(fixture("chat-openai")["response"])
    if call is not None:
        body["output"] = [
            {
                "type": "function_call",
                "id": f"fc_{call}",
                "call_id": f"call_{call}",
                "name": "look",
                "arguments": json.dumps({"i": call}),
                "status": "completed",
            }
        ]
    usage = body["usage"]
    usage["input_tokens"] = 5_000
    usage["input_tokens_details"]["cached_tokens"] = CACHE_READ
    usage["input_tokens_details"]["cache_write_tokens"] = CACHE_WRITE
    return Reply(json_body=body)


async def run_turn(  # noqa: PLR0913 - keyword-only options
    env: ProvidersEnv,
    provider: str,
    model: str,
    *,
    collapse: bool = True,
    width: int = 1,
    lifetime: str | None = None,
    retry: bool = False,
) -> list[dict[str, Any]]:
    """Run a turn of ``STEPS`` tool steps and return the request bodies.

    With ``retry``, step 3 fails with a retry prompt (a tool message
    without a result) and the turn has one more step.
    """
    if provider == "openai":
        replies = [openai_reply(i) for i in range(STEPS)] + [openai_reply(None)]
        env.fake.reply(route("openai", "/responses"), *replies)
    else:
        calls = list(range(STEPS))
        if retry:
            calls.insert(2, 9)
        replies = [openrouter_reply(i, width) for i in calls]
        replies.append(openrouter_reply(None))
        env.fake.reply(route("openrouter", "/chat/completions"), *replies)
    metered = env.component.chat_model(
        provider,  # type: ignore[arg-type]
        model,
        agent_id="a1",
        cache_lifetime=lifetime,
    )
    capabilities: list[Any] = [Caching()]
    if collapse:
        capabilities.insert(
            0, ToolResultCollapse(reducer=None, ledger=CollapseLedger(), keep_full=1)
        )
    agent = Agent(
        metered,
        instructions="Use the tool.",
        tools=[look],
        capabilities=capabilities,
    )
    seen = len(env.fake.seen)
    token = collapse_keep.set(1 if collapse else None)
    try:
        await agent.run(["history entry", CachePoint(), "now"])
    finally:
        collapse_keep.reset(token)
    bodies = [s.body for s in env.fake.seen[seen:]]
    assert all(isinstance(b, dict) for b in bodies)
    return [b for b in bodies if isinstance(b, dict)]


def strip_marks(value: Any) -> Any:
    """``value`` without cache marks: the cache key ignores them."""
    if isinstance(value, dict):
        return {
            k: strip_marks(v)
            for k, v in value.items()
            if k not in ("cache_control", "prompt_cache_breakpoint")
        }
    if isinstance(value, list):
        return [strip_marks(v) for v in value]
    return value


def plain(message: dict[str, Any]) -> str:
    """The text of a wire message without marks, as one canonical string."""
    marks = strip_marks(message)
    content = marks.get("content")
    if isinstance(content, list) and all(
        isinstance(c, dict) and c.get("type") == "text" for c in content
    ):
        marks["content"] = "".join(c["text"] for c in content)
    return json.dumps(marks, sort_keys=True)


def marked(messages: list[dict[str, Any]]) -> list[int]:
    """The indices of the messages that carry a breakpoint."""
    return [i for i, m in enumerate(messages) if "cache_control" in json.dumps(m)]


def blocks(message: dict[str, Any]) -> int:
    content = message.get("content")
    count = len(content) if isinstance(content, list) else int(bool(content))
    return count + len(message.get("tool_calls") or ())


def full_tool_messages(messages: list[dict[str, Any]]) -> list[int]:
    return [
        i
        for i, m in enumerate(messages)
        if m.get("role") == "tool" and "x" * 1_000 in json.dumps(m)
    ]


# ------------------------------------------- OpenRouter Anthropic form


@pytest.mark.parametrize(
    ("lifetime", "retry"), [(None, False), ("1h", False), (None, True)]
)
async def test_anthropic_breakpoint_stays_on_bytes_that_the_next_request_repeats(
    providers_env: StartEnv, lifetime: str | None, retry: bool
) -> None:
    env = await providers_env()
    bodies = await run_turn(
        env, "openrouter", ANTHROPIC, lifetime=lifetime, retry=retry
    )
    assert len(bodies) == STEPS + 1 + int(retry)
    if retry:
        assert "try again with another i" in json.dumps(bodies[3]["messages"][-1])
    requests = [b["messages"] for b in bodies]
    for n in range(len(requests) - 1):
        now, after = requests[n], requests[n + 1]
        # The cache entry that request n writes at its last breakpoint.
        written = marked(now)[-1]
        # Request n+1 repeats the same bytes up to that breakpoint ...
        assert [plain(m) for m in after[: written + 1]] == [
            plain(m) for m in now[: written + 1]
        ]
        # ... and a breakpoint of request n+1 reaches it within the lookback.
        reach = [
            i
            for i in marked(after)
            if i >= written
            and sum(blocks(m) for m in after[written + 1 : i + 1])
            < LOOKBACK_SAFE_BLOCKS
        ]
        assert reach, (n, written, marked(after))
        # The newest full result comes after the last breakpoint.
        full = full_tool_messages(after)
        assert all(i > marked(after)[-1] for i in full)
        if after[-1].get("role") == "tool" and not retry:
            assert len(after) - 1 in full
        # At most four breakpoints, also with the tools and instructions.
        text = json.dumps(bodies[n + 1])
        assert text.count("cache_control") <= 4


async def test_anthropic_without_collapse_keeps_the_end_breakpoint(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    bodies = await run_turn(env, "openrouter", ANTHROPIC, collapse=False)
    for body in bodies:
        messages = body["messages"]
        assert marked(messages)[-1] == len(messages) - 1


async def test_wide_step_keeps_the_previous_breakpoint(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    width = LOOKBACK_SAFE_BLOCKS + 2
    bodies = await run_turn(env, "openrouter", ANTHROPIC, width=width)
    requests = [b["messages"] for b in bodies]
    for n in range(1, len(requests) - 1):
        written = marked(requests[n])[-1]
        assert written in marked(requests[n + 1])
        after = requests[n + 1]
        assert [plain(m) for m in after[: written + 1]] == [
            plain(m) for m in requests[n][: written + 1]
        ]


def test_moving_breakpoint_positions() -> None:
    def roles(*names: str) -> list[dict[str, Any]]:
        return [{"role": n, "content": "c"} for n in names]

    # The first request: no tool result yet.
    assert moving_breakpoint(roles("system", "user"), 1) is None
    # One step: on the user message before the calling assistant message.
    assert moving_breakpoint(roles("system", "user", "assistant", "tool"), 1) == 1
    two = roles("system", "user", "assistant", "tool", "assistant", "tool")
    assert moving_breakpoint(two, 1) == 3
    # keep_full 2: before the oldest result still in full.
    assert moving_breakpoint(two, 2) == 1
    # A parallel batch of three stays in full: before its caller.
    batch = roles("system", "user", "assistant", "tool", "assistant", *["tool"] * 3)
    assert moving_breakpoint(batch, 1) == 3
    assert previous_breakpoint(two, 1) == 1
    assert previous_breakpoint(roles("system", "user", "assistant", "tool"), 1) == 1


# ------------------------------------------- OpenAI Responses form


async def test_openai_requests_repeat_the_prefix_up_to_the_newest_step(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    bodies = await run_turn(env, "openai", "gpt-6-luna", lifetime="30m")
    requests = [b["input"] for b in bodies]
    for n in range(1, len(requests) - 1):
        now, after = requests[n], requests[n + 1]
        # The items of request n before its newest result are repeated.
        assert [plain(i) for i in after[: len(now) - 1]] == [plain(i) for i in now[:-1]]
        # The newest result is in full; the one before it is collapsed.
        assert "x" * 1_000 in json.dumps(after[-1])
        assert "Earlier tool result, collapsed" in json.dumps(after[-3])
    # Only the instruction and history breakpoints: function_call_output
    # items carry none (see docs/design.md, section 13.6).
    for body in bodies[1:]:
        assert body["input"][-1]["type"] == "function_call_output"
        assert "prompt_cache_breakpoint" not in json.dumps(body["input"][-1])


# ------------------------------------------- the meter


@pytest.mark.parametrize(
    ("provider", "model"), [("openrouter", ANTHROPIC), ("openai", "gpt-6-luna")]
)
async def test_meter_records_cache_reads_and_writes_per_request(
    providers_env: StartEnv, provider: str, model: str
) -> None:
    env = await providers_env()
    await run_turn(env, provider, model)
    rows = await env.calls()
    assert len(rows) == STEPS + 1
    for row in rows:
        assert row["cache_read_tokens"] == CACHE_READ
        assert row["cache_write_tokens"] == CACHE_WRITE
