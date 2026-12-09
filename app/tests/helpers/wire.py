"""A conversation rig that records the provider wire form (TASK-197).

The rig runs code turns through ``ConversationRunner`` with the production
chat model: ``ProvidersComponent.chat_model`` for OpenRouter
``anthropic/claude-opus-5.5`` with a 1 hour cache lifetime and medium
reasoning effort, the file tools, the spill store and the refusal fallback.
``Caching`` and ``OpenRouterChatModel`` put the cache breakpoints as in
production. A fake provider API records each request body and answers from
a script. No test calls a provider.

Terms:

- **Conversation request**: a request of the chat model of the turn. One
  of its system messages holds the preamble. Other requests (the judge,
  the goal verifier, the advisor) are **side requests**.
- **Breakpoint prefix**: request n+1 sends the same content as request n up
  to the last cache breakpoint of request n, and has a breakpoint at most
  ``LOOKBACK_SAFE_BLOCKS`` blocks after it. The provider then reads the
  cache entry of request n back (``first_break``).
- **Append-only**: request n+1 sends the tools, the system messages and
  each message of request n unchanged, and adds messages at the end only
  (``append_break``). Opus 5.5 binds each thinking block to the content
  before it (the prefix check of preserved thinking). A change before a
  block makes the block invalid, and the provider can drop it, which moves
  the cached prefix from that block on.
"""

from __future__ import annotations

import copy
import json
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from hagent_app.agents.definition import ModelRef
from hagent_app.agents.models import Agent
from hagent_app.app import AppContext
from hagent_app.code.conversation import (
    PREAMBLE,
    ConversationParts,
    ConversationRunner,
    FileToolParts,
)
from hagent_app.code.history import history_store
from hagent_app.code.waker import TurnOutcome
from hagent_app.code.wakes import Wake
from hagent_app.config import Config
from hagent_app.ha import HAClient, StateCache
from hagent_app.pipeline.turns.component import provider_chat_model
from hagent_app.providers import ProvidersComponent
from hagent_app.repos.service import RepoService
from hagent_app.router.component import RetryingChatModels
from pydantic_ai._utils import _now_utc_clock
from pydantic_ai.models._prompt_cache import LOOKBACK_SAFE_BLOCKS

from helpers.fake_providers import FakeProviders, _json_reply, fixture, provider_options
from helpers.runtime import seed_runtime
from helpers.tools import Harness, harness

OPUS = "anthropic/claude-opus-5.5"
CHAT_ROUTE = "openrouter.test/api/v1/chat/completions"
# A rough token count of wire text: 4 characters for each token.
CHARS_PER_TOKEN = 4

type Step = Callable[[dict[str, Any]], dict[str, Any]]


# ------------------------------------------------------------ replies


def _body(message: dict[str, Any], finish: str, prompt: int) -> dict[str, Any]:
    body: dict[str, Any] = copy.deepcopy(fixture("chat-openrouter")["response"])
    body["model"] = OPUS
    body["provider"] = "Anthropic"
    choice = body["choices"][0]
    choice["finish_reason"] = finish
    choice["native_finish_reason"] = finish
    choice["message"] = message
    usage = body["usage"]
    usage["prompt_tokens"] = prompt
    usage["completion_tokens"] = 50
    usage["total_tokens"] = prompt + 50
    return body


def _reasoning(n: int) -> dict[str, Any]:
    """The reasoning of a response, with a signature, as OpenRouter sends
    the thinking of Claude."""
    text = f"thinking about step {n}"
    return {
        "reasoning": text,
        "reasoning_details": [
            {
                "type": "reasoning.text",
                "text": text,
                "signature": f"sig-{n}-" + "s" * 40,
                "format": "anthropic-claude-v1",
                "index": 0,
            }
        ],
    }


def tokens(request: dict[str, Any]) -> int:
    return len(json.dumps(request)) // CHARS_PER_TOKEN


def calls(*items: tuple[str, dict[str, Any]], n: int = 0) -> Step:
    """A step that calls the tools of ``items`` in one response."""

    def step(request: dict[str, Any]) -> dict[str, Any]:
        message = {
            "role": "assistant",
            "content": None,
            **_reasoning(n),
            "tool_calls": [
                {
                    "id": f"toolu_{n}_{k}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for k, (name, args) in enumerate(items)
            ],
        }
        return _body(message, "tool_calls", tokens(request))

    return step


def answer(text: str, n: int = 0) -> Step:
    """A step that ends the turn with ``text``."""

    def step(request: dict[str, Any]) -> dict[str, Any]:
        message = {"role": "assistant", "content": text, **_reasoning(n)}
        return _body(message, "stop", tokens(request))

    return step


def side_answer(request: dict[str, Any]) -> dict[str, Any]:
    """The reply to a side request: a verdict of the judge (all good), or
    a text."""
    if "response_format" in request:
        text = json.dumps({"result": {"kind": "AllGood", "data": {}}})
        return _body({"role": "assistant", "content": text}, "stop", tokens(request))
    return _body({"role": "assistant", "content": "ok"}, "stop", tokens(request))


# ------------------------------------------------------------ the fake API


def is_conversation(body: dict[str, Any]) -> bool:
    return any(
        m.get("role") == "system" and PREAMBLE[:60] in json.dumps(m)
        for m in body.get("messages") or []
    )


@dataclass
class Script:
    """The steps of the conversation requests, in order, and the body of
    each request. ``before`` runs before each conversation step."""

    steps: list[Step] = field(default_factory=list)
    bodies: list[dict[str, Any]] = field(default_factory=list)
    side: list[dict[str, Any]] = field(default_factory=list)
    before: Callable[[int], None] | None = None

    def handle(self, body: dict[str, Any]) -> dict[str, Any]:
        if not is_conversation(body):
            self.side.append(body)
            return side_answer(body)
        self.bodies.append(body)
        if self.before is not None:
            self.before(len(self.bodies) - 1)
        if not self.steps:
            return answer("done", len(self.bodies))(body)
        return self.steps.pop(0)(body)


class ScriptedProviders(FakeProviders):
    """``FakeProviders`` that answers the chat route from ``script``."""

    def __init__(self, script: Script) -> None:
        super().__init__()
        self.script = script

    async def _handle(self, request: httpx2.Request) -> httpx2.Response:
        key = f"{request.url.host}{request.url.path}"
        if key != CHAT_ROUTE:
            return await super()._handle(request)
        body = json.loads(request.content)
        reply = self.script.handle(body)
        return _json_reply(200, reply, streamed=body.get("stream") is True)


# ------------------------------------------------------------ the rig


@dataclass
class WireRig:
    h: Harness
    repos: RepoService
    script: Script
    runner: ConversationRunner
    turns: int = 0
    clock: list[datetime] = field(default_factory=list)

    def now(self) -> datetime:
        return self.clock[0] if self.clock else datetime.now(UTC)

    def at(self, when: datetime) -> None:
        """Set the clock of Pydantic AI and of the runner to ``when``."""
        self.clock[:] = [when]

    async def agent(self, **changes: Any) -> Agent:
        """A code agent with the default capabilities on Opus 5.5 through
        OpenRouter, with a 1 hour cache lifetime."""
        changes.setdefault("operator_instructions", "Keep the rooms warm.")
        changes.setdefault("budget", {"daily_usd": 1000})
        changes.setdefault(
            "models",
            {
                "chat": {
                    "provider": "openrouter",
                    "model": OPUS,
                    "reasoning_effort": "medium",
                },
                "cache_lifetime": "1h",
            },
        )
        changes["models"] = dict(changes["models"])
        lifetime = changes["models"].pop("cache_lifetime", None)
        agent = await self.h.agent(kind="code", **changes)
        if lifetime is not None:
            # TASK-82.2: a code agent sets its cache lifetime in [runtime].
            agent = await seed_runtime(
                self.h.db, agent, {"models.cache_lifetime": lifetime}
            )
        await self.repos.sync(agent.id)
        tree = self.repos.paths(agent.id).tree
        (tree / "AGENTS.md").write_text("# Agent\n\nKeep the code small.\n")
        return agent

    async def turn(
        self, agent: Agent, steps: list[Step], wake: Wake | None = None
    ) -> tuple[TurnOutcome, int]:
        """Run one turn with ``steps``. Return its outcome and the index of
        its first conversation request."""
        self.turns += 1
        self.script.steps = list(steps)
        start = len(self.script.bodies)
        outcome = await self.runner(agent, wake or chat("hello"), self.turns)
        return outcome, start


def chat(text: str) -> Wake:
    wake = Wake()
    wake.add_chat({"text": text})
    return wake


@asynccontextmanager
async def wire_rig(tmp_path: Path, tests: Any) -> AsyncIterator[WireRig]:
    """The rig. ``tests`` is the fake test runner of ``run_command``."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    async with harness(tmp_path) as h:
        script = Script()
        fake = ScriptedProviders(script)
        data = tmp_path / "data"
        data.mkdir()
        config = Config(
            ha_url="ws://unused.invalid/api/websocket",
            ha_token="unused",  # noqa: S106 - not a secret
            data_dir=data,
            options={"providers": provider_options()},
        )
        ha = HAClient(config.ha_url, config.ha_token)  # never started
        ctx = AppContext(config, h.db, ha, StateCache(ha), "test-installation")
        providers = ProvidersComponent(http_client=fake.client())
        await providers.start(ctx)
        repos = RepoService(h.db, tmp_path / "agents")
        models = RetryingChatModels(
            lambda ref, agent_id, lifetime: provider_chat_model(
                providers, ref, agent_id, lifetime
            )
        )
        runner = ConversationRunner(
            ConversationParts(
                db=h.db,
                model_for=models,
                store=lambda _agent_id, root: history_store(root),
                executor=lambda: h.executor,
                repos=lambda: repos,
                cache_table=lambda: providers.cache_table,
                files=FileToolParts(tests=lambda: tests),
                spill_root=tmp_path / "spill",
                refusal_fallback=lambda: ModelRef(provider="openrouter", model=OPUS),
            )
        )
        rig = WireRig(h, repos, script, runner)
        runner.parts.now = rig.now
        # Private Pydantic AI API: ``_now_utc_clock`` is the context
        # variable that ``now_utc`` reads, so the rig moves the request time
        # here. A Pydantic AI upgrade can rename or remove it. Check it first
        # when the wire tests fail after an upgrade.
        token = _now_utc_clock.set(rig.now)
        try:
            yield rig
        finally:
            _now_utc_clock.reset(token)
            await providers.stop()


# ------------------------------------------------------------ the diff


def strip_marks(value: Any) -> Any:
    """``value`` without cache marks: the cache key ignores them. A string
    content is one text block, as the provider maps it."""
    if isinstance(value, dict):
        out = {k: strip_marks(v) for k, v in value.items() if k != "cache_control"}
        if isinstance(out.get("content"), str):
            out["content"] = [{"type": "text", "text": out["content"]}]
        return out
    if isinstance(value, list):
        return [strip_marks(v) for v in value]
    return value


def canon(value: Any) -> str:
    return json.dumps(strip_marks(value), sort_keys=True)


def marked(messages: list[dict[str, Any]]) -> list[int]:
    """The indexes of the messages that carry a cache breakpoint."""
    return [i for i, m in enumerate(messages) if "cache_control" in json.dumps(m)]


def blocks(message: dict[str, Any]) -> int:
    content = message.get("content")
    count = len(content) if isinstance(content, list) else int(bool(content))
    return count + len(message.get("tool_calls") or ())


@dataclass
class Break:
    """Where request ``after`` stops repeating request ``before``:
    ``where`` is ``"tools"``, ``"message"``, ``"reach"`` or empty (no
    break). ``tokens`` is the rough token offset of the first difference."""

    where: str
    index: int | None = None
    tokens: int | None = None
    before: str = ""
    after: str = ""

    @property
    def stable(self) -> bool:
        return self.where == ""

    def __str__(self) -> str:
        if self.stable:
            return "stable"
        return (
            f"{self.where} at message {self.index} (~{self.tokens} tokens)\n"
            f"  before: {self.before!r}\n  after:  {self.after!r}"
        )


def _first_difference(
    before: dict[str, Any], after: dict[str, Any], upto: int
) -> Break | None:
    if canon(before.get("tools")) != canon(after.get("tools")):
        return Break("tools", tokens=0)
    one, two = before["messages"], after["messages"]
    size = len(canon(before.get("tools")))
    for i in range(min(upto, len(one))):
        a = canon(one[i])
        b = canon(two[i]) if i < len(two) else ""
        if a != b:
            offset = next(
                (k for k, (x, y) in enumerate(zip(a, b, strict=False)) if x != y),
                min(len(a), len(b)),
            )
            return Break(
                "message",
                i,
                (size + offset) // CHARS_PER_TOKEN,
                a[max(0, offset - 60) : offset + 120],
                b[max(0, offset - 60) : offset + 120],
            )
        size += len(a)
    return None


def first_break(before: dict[str, Any], after: dict[str, Any]) -> Break:
    """The breakpoint prefix check of ``after`` against ``before``."""
    one, two = before["messages"], after["messages"]
    bps = marked(one)
    written = bps[-1] if bps else len(one) - 1
    found = _first_difference(before, after, written + 1)
    if found is not None:
        return found
    reach = [
        i
        for i in marked(two)
        if i >= written
        and sum(blocks(m) for m in two[written + 1 : i + 1]) < LOOKBACK_SAFE_BLOCKS
    ]
    return Break("") if reach else Break("reach", written)


def append_break(before: dict[str, Any], after: dict[str, Any]) -> Break:
    """The append-only check of ``after`` against ``before``."""
    found = _first_difference(before, after, len(before["messages"]))
    return Break("") if found is None else found
