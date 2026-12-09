"""Evaluate compaction strategies on recorded conversation histories (TASK-122).

This is a development script. The app does not import it.

Run it from the repository root:

    uv run --directory app python ../scripts/compaction_eval.py \\
        /path/to/brain/.hagent/history \\
        --chat-model openai:gpt-5.5 \\
        --summary-model openai:gpt-5.5-mini \\
        --judge-model openai-decisions:gpt-6-luna \\
        --target-fraction 0.5 --questions 10 --out /tmp/compaction-eval

Terms:

- **History**: one recorded message list. The script reads the newest
  snapshot of a run of a ``FileStepStore`` folder (``.hagent/history``), a
  snapshot JSON file, or a JSON list of messages.
- **Strategy**: one compaction chain (``STRATEGIES``). The script builds a
  new instance for each history, because ``RelevanceCompaction`` keeps its
  judgements on the instance.
- **Target**: the token count that a strategy compacts to. It is
  ``--target-tokens``, or ``--target-fraction`` of the history size. The
  script measures sizes with the text estimate of the harness
  (``estimate_token_count``), before and after.
- **Kept text**: the text of the compacted history without the parts that a
  strategy wrote (a summary, a receipt). A truncated tool result stays in the
  kept text.
- **Fact**: an exact value from the original history (a file path, an
  identifier, a number, an error line). The regular expressions in
  ``FACT_PATTERNS`` find the facts. Facts of the system prompt and the
  thinking parts do not count.
- **Removed fact**: a fact that is not in the kept text. The questions of a
  strategy come only from its removed facts.
- **Recall**: the share of questions that the chat model answers correctly
  from the compacted history. The score is deterministic: a normalised exact
  match, or the fact inside the answer at word boundaries. The grade model
  (``--grade-model``) is optional. Its result is a separate column.

The script reads API keys only from the environment: ``HAGENT_OPENAI_API_KEY``
(else ``OPENAI_API_KEY``), ``HAGENT_OPENROUTER_API_KEY`` (else
``OPENROUTER_API_KEY``) and ``HAGENT_ANTHROPIC_API_KEY`` (else
``ANTHROPIC_API_KEY``, TASK-195). It writes ``report.md`` and ``rows.json`` to
``--out``. Keep the output and the histories out of the repository.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import time
import unicodedata
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from hagent_app.code.context import clamp
from hagent_app.providers.chat import build_chat_model, reported_cost, token_usage
from hagent_app.providers.config import (
    KEY_ENV,
    ConfigKeySource,
    Provider,
    ProvidersConfig,
)
from hagent_app.providers.errors import PriceUnknownError
from hagent_app.providers.prices import PriceTable
from pydantic_ai.messages import (
    BaseToolReturnPart,
    CompactionPart,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import (
    Model,
    ModelRequestContext,
    ModelRequestParameters,
    StreamedResponse,
)
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.compaction import (
    ClearToolResults,
    CompactionReceiptPart,
    CompactionStrategy,
    DeduplicateFileReads,
    RelevanceCompaction,
    SummarizingCompaction,
    TieredCompaction,
    compact_now,
    estimate_token_count,
)
from pydantic_ai_harness.step_persistence import FileStepStore

# The CompactionPart metadata key of a summary of SummarizingCompaction.
SUMMARY_METADATA_KEY = "pydantic-ai-harness.compaction.summary.v1"
# The context of a stored history (as FileStepStore validates a snapshot).
STORED_HISTORY_CONTEXT = {"pydantic_ai": {"rebuild_unrecorded_tool_files": True}}
# The SDK default key variable of each provider, after the hagent variable.
SDK_KEY_ENV = {
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}
# The price provider of each model provider (the app meters decisions as
# "openai-decisions").
PRICE_PROVIDERS = {
    "openai": ("openai",),
    "openrouter": ("openrouter",),
    "anthropic": ("anthropic",),
    "openai-decisions": ("openai-decisions", "openai"),
}
MODEL_PROVIDERS = tuple(PRICE_PROVIDERS)

STRATEGIES = ("summarize", "relevance", "relevance-summary", "clear", "tiered")

# Fact extraction. Each pattern has a kind. The order sets the kind order of
# the round robin.
FACT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "error",
        re.compile(r"\b[A-Z]\w*(?:Error|Exception|Warning)\b: [^\n]{3,}"),
    ),
    (
        "path",
        re.compile(r"(?<![\w/.-])(?:/|\./)?(?:[\w.-]+/)+[\w.-]*\w\.[A-Za-z]\w{0,7}\b"),
    ),
    (
        "identifier",
        re.compile(
            r"\b(?:[a-z][a-z0-9]*_[a-z0-9_]*\.[a-z0-9_]+"  # dotted, with _
            r"|[a-z][a-z0-9]*\.[a-z0-9]*_[a-z0-9_]+"
            r"|[a-z][a-z0-9]*(?:_[a-z0-9]+){2,}"  # snake_case, 3+ words
            r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
            r"|(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40})\b"
        ),
    ),
    (
        "number",
        re.compile(r"(?<![\w.,])-?\d[\d,]*(?:\.\d+)?(?![\w]|\.\d)"),
    ),
)
# The shortest fact, in characters. "1", "0" and "ok" match too many answers.
MIN_FACT_CHARS = 3
# The longest error fact, in characters (cut at a word boundary).
MAX_ERROR_CHARS = 100
# The characters of context on each side of a fact for the question model.
CONTEXT_CHARS = 700
# Questions in one answer request.
DEFAULT_ANSWER_BATCH = 25
# An answer that holds the fact matches only when it is at most this many
# characters longer than the fact (a list of many values does not match).
CONTAINS_SLACK = 60
UNKNOWN = "UNKNOWN"

QUESTION_PROMPT = """\
Below is an excerpt from an earlier conversation of a software agent. The \
value `{fact}` occurs in it.

Write one question whose exact answer is `{fact}`. The question must name \
enough context (the tool, the file, the topic, the step) that a reader of the \
whole conversation can find the value. The question must not contain the \
value. Reply with the question only, on one line.

<excerpt source="{source}">
{excerpt}
</excerpt>"""

ANSWER_PROMPT = """\
Answer each question below from the earlier conversation only. Do not call \
tools. For each question, give only the exact value (a path, an identifier, a \
number or an error text), with no explanation. Write one line per question, \
as `N. value`. When the conversation does not hold the answer, write \
`N. UNKNOWN`.

{questions}"""

TRANSCRIPT_PROMPT = """\
The transcript of an earlier conversation follows.

<transcript>
{transcript}
</transcript>

"""

GRADE_PROMPT = """\
A question has the expected answer `{expected}`. The given answer is \
`{answer}`. Does the given answer state the same value as the expected answer \
(not a different value and not only a part of it)? Reply YES or NO only."""


# Models and keys


def parse_model_spec(spec: str) -> tuple[str, str]:
    """Split ``provider:model`` at the first colon."""
    provider, sep, model = spec.partition(":")
    if not sep or not model or provider not in MODEL_PROVIDERS:
        msg = (
            f"model {spec!r} needs the form provider:model, with provider in "
            f"{', '.join(MODEL_PROVIDERS)}"
        )
        raise ValueError(msg)
    return provider, model


def env_keys(env: Mapping[str, str]) -> dict[str, str]:
    """The hagent key variables, filled from the SDK variables when unset."""
    keys: dict[str, str] = {}
    for provider, name in KEY_ENV.items():
        value = env.get(name) or env.get(SDK_KEY_ENV[provider])
        if value:
            keys[name] = value
    return keys


def build_model(spec: str, env: Mapping[str, str] | None = None) -> Model:
    """Create the model of ``spec`` with a key from the environment."""
    provider, name = parse_model_spec(spec)
    keys = env_keys(os.environ if env is None else env)
    if provider == "openai-decisions":
        from pydantic_ai.models.openai_decisions import (  # noqa: PLC0415
            OpenAIDecisionsModel,
        )
        from pydantic_ai.providers.openai import OpenAIProvider  # noqa: PLC0415

        return OpenAIDecisionsModel(
            name, provider=OpenAIProvider(api_key=keys.get(KEY_ENV["openai"]))
        )
    config = ProvidersConfig()
    chat_provider: Provider = cast("Provider", provider)
    return build_chat_model(
        chat_provider,
        name,
        ConfigKeySource(config, env=keys),
        config,
        read_timeout=config.chat_read_timeout_seconds,
        compaction_timeout=config.chat_request_timeout_seconds,
    )


# Metering


@dataclass(slots=True)
class Call:
    """One metered model request."""

    role: str
    model: str
    input_tokens: int
    cache_read_tokens: int
    output_tokens: int
    cost_usd: float | None
    price_source: str | None


@dataclass(slots=True)
class Ledger:
    """The metered requests of one phase."""

    calls: list[Call] = field(default_factory=list)

    def totals(self) -> dict[str, Any]:
        unknown = [c for c in self.calls if c.cost_usd is None]
        roles: dict[str, dict[str, Any]] = {}
        for c in self.calls:
            role = roles.setdefault(
                c.role,
                {"requests": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0},
            )
            role["requests"] += 1
            role["input_tokens"] += c.input_tokens
            role["output_tokens"] += c.output_tokens
            role["cost_usd"] += c.cost_usd or 0.0
        return {
            "requests": len(self.calls),
            "input_tokens": sum(c.input_tokens for c in self.calls),
            "cache_read_tokens": sum(c.cache_read_tokens for c in self.calls),
            "output_tokens": sum(c.output_tokens for c in self.calls),
            "cost_usd": sum(c.cost_usd or 0.0 for c in self.calls),
            "unpriced_requests": len(unknown),
            "by_role": roles,
        }


class Pricer:
    """Prices a response with the app price table."""

    def __init__(self, table: PriceTable) -> None:
        self.table = table

    def price(
        self, provider: str, model: str, response: ModelResponse
    ) -> tuple[float | None, str | None]:
        usage = token_usage(response.usage)
        for price_provider in PRICE_PROVIDERS.get(provider, (provider,)):
            try:
                priced = self.table.cost(price_provider, model, usage)
            except PriceUnknownError:
                continue
            return float(priced.usd), priced.source
        reported = reported_cost(response)
        if reported is not None:
            return float(reported), "reported"
        return None, None


class MeteredModel(WrapperModel):
    """A model that records each request in a ledger."""

    def __init__(  # noqa: PLR0913
        self,
        wrapped: Model,
        *,
        role: str,
        ledger: Ledger,
        pricer: Pricer,
        provider: str,
        model: str,
    ) -> None:
        super().__init__(wrapped)
        self.role = role
        self.ledger = ledger
        self.pricer = pricer
        self.provider_name = provider
        self.model_ref = model

    def _record(self, response: ModelResponse) -> None:
        cost, source = self.pricer.price(self.provider_name, self.model_ref, response)
        usage = response.usage
        self.ledger.calls.append(
            Call(
                self.role,
                f"{self.provider_name}:{self.model_ref}",
                usage.input_tokens,
                usage.cache_read_tokens,
                usage.output_tokens,
                cost,
                source,
            )
        )

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        response = await self.wrapped.request(
            messages, model_settings, model_request_parameters
        )
        self._record(response)
        return response

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: Any = None,
    ) -> AsyncIterator[StreamedResponse]:
        async with self.wrapped.request_stream(
            messages, model_settings, model_request_parameters, run_context
        ) as stream:
            yield stream
        self._record(stream.get())

    async def compact_messages(
        self, request_context: ModelRequestContext, *, instructions: str | None = None
    ) -> ModelResponse:
        """An on-demand compaction (TASK-195) is one metered request."""
        response = await self.wrapped.compact_messages(
            request_context, instructions=instructions
        )
        self._record(response)
        return response


@dataclass(slots=True)
class ModelSpec:
    """A model and its ``provider:model`` name."""

    spec: str
    model: Model

    def metered(self, role: str, ledger: Ledger, pricer: Pricer) -> MeteredModel:
        provider, name = parse_model_spec(self.spec)
        return MeteredModel(
            self.model,
            role=role,
            ledger=ledger,
            pricer=pricer,
            provider=provider,
            model=name,
        )


@dataclass(slots=True)
class Models:
    """The models of an evaluation. ``judge`` is needed by the relevance
    strategies only. ``question`` writes the questions. ``grade`` is
    optional."""

    chat: ModelSpec
    summary: ModelSpec
    question: ModelSpec
    judge: ModelSpec | None = None
    grade: ModelSpec | None = None


# Strategies


def file_key(call: ToolCallPart) -> str | None:
    """The key of a ``read_file`` call of the harness ``FileSystem``: the path
    and the line range, so a partial read never replaces a full read."""
    if call.tool_name != "read_file":
        return None
    args = call.args_as_dict()
    path = args.get("path")
    if not isinstance(path, str):
        return None
    return json.dumps([path, args.get("offset", 1), args.get("limit")])


# The settings of the turn chain of the app before TASK-167 (the strategy
# ``tiered``). The app now resets the history (``ResetCompaction``); the
# script keeps the old chain for comparison.
COMPACTION_KEEP_PAIRS = 2
COMPACTION_MIN_CLEAR_TOKENS = 4_000
SUMMARY_KEEP_MESSAGES = 20
SUMMARY_KEEP_SHARE = 4


def app_clear_tier() -> ClearToolResults[None]:
    """The ClearToolResults tier of the old turn chain."""
    return ClearToolResults(
        max_tokens=1,
        keep_pairs=COMPACTION_KEEP_PAIRS,
        min_clear_tokens=COMPACTION_MIN_CLEAR_TOKENS,
        clear_tool_inputs=True,
    )


def app_summary_tier(summary: Model, target: int) -> SummarizingCompaction[None]:
    """The summary tier of the old turn chain."""
    return SummarizingCompaction(
        model=summary,
        max_messages=1,
        keep_messages=SUMMARY_KEEP_MESSAGES,
        keep_tokens=target // SUMMARY_KEEP_SHARE,
    )


def _need(model: Model | None, name: str, what: str) -> Model:
    if model is None:
        msg = f"strategy {name} needs {what}"
        raise ValueError(msg)
    return model


def build_strategy(
    name: str, target: int, *, summary: Model | None, judge: Model | None
) -> CompactionStrategy[None]:
    """A new instance of strategy ``name`` that compacts to ``target``.
    ``compact_now`` applies no trigger, but ``RelevanceCompaction`` needs
    one, so it gets ``max_tokens=1``."""
    match name:
        case "summarize":
            return app_summary_tier(_need(summary, name, "a summary model"), target)
        case "relevance":
            return RelevanceCompaction(
                _need(judge, name, "--judge-model"), max_tokens=1, target_tokens=target
            )
        case "relevance-summary":
            return RelevanceCompaction(
                _need(judge, name, "--judge-model"),
                summarizer=SummarizingCompaction(
                    model=_need(summary, name, "a summary model")
                ),
                max_tokens=1,
                target_tokens=target,
            )
        case "clear":
            return TieredCompaction(
                tiers=[DeduplicateFileReads(file_key=file_key), app_clear_tier()],
                target_tokens=target,
            )
        case "tiered":
            summary_model = _need(summary, name, "a summary model")
            # The tiers of the turn chain before TASK-167 (TASK-121): the
            # clamp and the superseded file reads come first.
            return TieredCompaction(
                tiers=[
                    clamp(),
                    DeduplicateFileReads(file_key=file_key),
                    app_clear_tier(),
                    app_summary_tier(summary_model, target),
                ],
                target_tokens=target,
            )
    msg = f"unknown strategy {name}; use {', '.join(STRATEGIES)}"
    raise ValueError(msg)


# Histories


@dataclass(slots=True)
class History:
    """One recorded message list."""

    id: str
    messages: list[ModelMessage]


def _validate(raw: Any) -> list[ModelMessage]:
    return ModelMessagesTypeAdapter.validate_python(raw, context=STORED_HISTORY_CONTEXT)


async def _store_histories(root: Path, last: int) -> list[History]:
    store = FileStepStore(root, media_store=None)
    runs = await store.list_runs()
    out: list[History] = []
    for record in runs[-last:] if last > 0 else runs:
        snapshot = await store.latest_snapshot(run_id=record.run_id)
        if snapshot is None:
            snapshot = await store.latest_snapshot(
                run_id=record.run_id, include_interrupted=True
            )
        if snapshot is not None:
            out.append(History(f"{root.name}/{record.run_id}", snapshot.messages))
    return out


async def load_histories(paths: Iterable[Path], last: int) -> list[History]:
    """Load the histories of ``paths``: a step store folder, a brain folder
    (with ``.hagent/history``), one run folder, a snapshot JSON file, or a JSON
    list of messages. ``last`` is the count of newest runs per store (0: all)."""
    out: list[History] = []
    for path in paths:
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            messages = raw["messages"] if isinstance(raw, dict) else raw
            out.append(History(path.stem, _validate(messages)))
        elif (path / ".hagent" / "history").is_dir():
            out.extend(await _store_histories(path / ".hagent" / "history", last))
        elif (path / "run.json").is_file():
            store = FileStepStore(path.parent, media_store=None)
            snapshot = await store.latest_snapshot(
                run_id=path.name, include_interrupted=True
            )
            if snapshot is not None:
                out.append(History(path.name, snapshot.messages))
        elif path.is_dir():
            out.extend(await _store_histories(path, last))
        else:
            msg = f"no history at {path}"
            raise FileNotFoundError(msg)
    return out


# Text of a history


def is_generated(part: Any) -> bool:
    """A part that a strategy wrote: a summary or a receipt."""
    if isinstance(part, CompactionReceiptPart):
        return True
    if isinstance(part, CompactionPart):
        return bool(part.metadata and part.metadata.get(SUMMARY_METADATA_KEY))
    return False


def part_text(part: Any) -> str | None:
    """The text of a part that can hold a fact, or ``None``. The system
    prompt and thinking do not count."""
    text: str | None = None
    if isinstance(part, UserPromptPart):
        text = part.content if isinstance(part.content, str) else str(part.content)
    elif isinstance(part, BaseToolReturnPart):
        text = part.model_response_str()
    elif isinstance(part, RetryPromptPart):
        text = part.model_response()
    elif isinstance(part, TextPart | CompactionPart):
        text = part.content or ""
    elif isinstance(part, ToolCallPart):
        text = part.args_as_json_str()
    return text


@dataclass(slots=True)
class Unit:
    """One part of the original history that can hold facts."""

    index: int
    source: str
    text: str


def units(messages: Sequence[ModelMessage]) -> list[Unit]:
    """The parts of ``messages`` that hold facts, without generated parts."""
    out: list[Unit] = []
    for i, message in enumerate(messages):
        for part in message.parts:
            if is_generated(part):
                continue
            text = part_text(part)
            if not text:
                continue
            name = getattr(part, "tool_name", None)
            kind = type(part).__name__
            out.append(Unit(i, f"{kind} {name}" if name else kind, text))
    return out


def kept_text(messages: Sequence[ModelMessage]) -> str:
    """The kept text of a compacted history: all text but the generated
    parts, the system prompt and the instructions included."""
    chunks: list[str] = []
    for message in messages:
        if isinstance(message, ModelRequest) and message.instructions:
            chunks.append(message.instructions)
        for part in message.parts:
            if is_generated(part):
                continue
            text = part_text(part)
            if text is None:
                content = getattr(part, "content", None)
                text = content if isinstance(content, str) else None
            if text:
                chunks.append(text)
    return "\n\x00\n".join(chunks)


# Facts and questions


@dataclass(slots=True)
class Fact:
    """A candidate fact and where it occurs first."""

    value: str
    kind: str
    unit: int
    source: str
    excerpt: str


def _clip_error(value: str) -> str:
    value = value.strip()
    if len(value) <= MAX_ERROR_CHARS:
        return value
    cut = value[:MAX_ERROR_CHARS]
    space = cut.rfind(" ")
    return cut[:space] if space > MAX_ERROR_CHARS // 2 else cut


def _usable(kind: str, value: str) -> bool:
    if len(value) < MIN_FACT_CHARS:
        return False
    if kind == "number":
        digits = sum(ch.isdigit() for ch in value)
        return digits >= MIN_FACT_CHARS - 1 and not re.fullmatch(r"0+", value)
    return True


def extract_facts(history_units: Sequence[Unit]) -> list[Fact]:
    """The distinct facts of the units, each at its first occurrence."""
    seen: dict[str, Fact] = {}
    for n, unit in enumerate(history_units):
        for kind, pattern in FACT_PATTERNS:
            for match in pattern.finditer(unit.text):
                value = match.group(0)
                if kind == "error":
                    value = _clip_error(value)
                value = value.rstrip(".,;:")
                if not _usable(kind, value) or value in seen:
                    continue
                start = max(match.start() - CONTEXT_CHARS, 0)
                end = min(match.end() + CONTEXT_CHARS, len(unit.text))
                seen[value] = Fact(value, kind, n, unit.source, unit.text[start:end])
    return list(seen.values())


def order_facts(facts: Sequence[Fact], seed: int) -> list[Fact]:
    """A seeded order of the facts: shuffled within each kind, then the kinds
    in turn, so that each strategy picks from the same order."""
    rng = random.Random(seed)  # noqa: S311 - a sample, not a secret
    by_kind: dict[str, list[Fact]] = {}
    for fact in facts:
        by_kind.setdefault(fact.kind, []).append(fact)
    queues = []
    for kind, _ in FACT_PATTERNS:
        group = by_kind.get(kind, [])
        rng.shuffle(group)
        queues.append(group)
    out: list[Fact] = []
    while any(queues):
        out.extend(queue.pop(0) for queue in queues if queue)
    return out


def present(value: str, text: str) -> bool:
    """Whether ``value`` occurs in ``text`` at word boundaries (case folded)."""
    pattern = r"(?<!\w)" + re.escape(value.casefold()) + r"(?!\w)"
    return re.search(pattern, text.casefold()) is not None


def removed_facts(ordered: Sequence[Fact], kept: str) -> list[Fact]:
    """The facts that the kept text does not hold, in the given order."""
    return [fact for fact in ordered if not present(fact.value, kept)]


@dataclass(slots=True)
class Question:
    """A question and its expected answer (the fact)."""

    id: int
    fact: str
    kind: str
    source: str
    text: str


async def send(
    model: Model,
    messages: list[ModelMessage],
    model_settings: ModelSettings | None = None,
    params: ModelRequestParameters | None = None,
) -> ModelResponse:
    """One direct model request. A direct ``Model.request`` does not prepare
    the history as an agent run does, so ``send`` calls
    ``prepare_messages`` first: it drops or renders the parts that only the
    harness reads (capability loads, tool availability and settings deltas,
    instruction deltas, retry feedback, summaries). Then it keeps each tool
    call paired with its reply."""
    params = params or ModelRequestParameters()
    prepared = pair_tool_calls(model.prepare_messages(list(messages), params))
    return await model.request(prepared, model_settings, params)


async def ask_question(model: Model, fact: Fact) -> str:
    """One request to the question model. Return the question text."""
    prompt = QUESTION_PROMPT.format(
        fact=fact.value, source=fact.source, excerpt=fact.excerpt
    )
    response = await send(
        model,
        [ModelRequest(parts=[UserPromptPart(prompt)])],
        None,
        ModelRequestParameters(),
    )
    text = response.text or ""
    return text.strip().splitlines()[0].strip() if text.strip() else ""


def valid_question(question: str, fact: str) -> bool:
    """A question is valid when it is not empty and does not hold the fact."""
    return bool(question) and normalise(fact) not in normalise(question)


class QuestionBank:
    """Writes questions on demand and keeps them for all strategies of one
    history, so that the strategies share questions where they share
    removed facts."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self.questions: dict[str, Question | None] = {}

    async def pick(self, facts: Sequence[Fact], count: int) -> list[Question]:
        """The first ``count`` facts in order that get a valid question."""
        out: list[Question] = []
        for fact in facts:
            if len(out) >= count:
                break
            if fact.value not in self.questions:
                text = await ask_question(self.model, fact)
                self.questions[fact.value] = (
                    Question(
                        len(self.questions) + 1,
                        fact.value,
                        fact.kind,
                        fact.source,
                        text,
                    )
                    if valid_question(text, fact.value)
                    else None
                )
            question = self.questions[fact.value]
            if question is not None:
                out.append(question)
        return out


# Answers


def _reply_id(part: Any) -> str | None:
    """The tool call ID that a request part replies to, or ``None``."""
    if isinstance(part, UserPromptPart) or getattr(part, "tool_name", None) is None:
        return None
    value = getattr(part, "tool_call_id", None)
    return value if isinstance(value, str) else None


def pair_tool_calls(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """``messages`` without tool calls that have no reply and without
    replies that have no call. A provider refuses either."""
    calls = {
        part.tool_call_id
        for message in messages
        if isinstance(message, ModelResponse)
        for part in message.parts
        if isinstance(part, ToolCallPart)
    }
    replies = {
        reply
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if (reply := _reply_id(part)) is not None
    }
    out: list[ModelMessage] = []
    for message in messages:
        if isinstance(message, ModelResponse):
            parts: list[Any] = [
                p
                for p in message.parts
                if not isinstance(p, ToolCallPart) or p.tool_call_id in replies
            ]
        else:
            parts = [
                p
                for p in message.parts
                if (reply := _reply_id(p)) is None or reply in calls
            ]
        if parts:
            out.append(cast("ModelMessage", replace(cast(Any, message), parts=parts)))
    return out


def answer_messages(
    history: Sequence[ModelMessage], questions: Sequence[Question], mode: str
) -> list[ModelMessage]:
    """The messages of one answer request."""
    listed = "\n".join(f"{n}. {q.text}" for n, q in enumerate(questions, 1))
    prompt = ANSWER_PROMPT.format(questions=listed)
    if mode == "transcript":
        from pydantic_ai_harness.compaction._summarizing_compaction import (  # noqa: PLC0415
            format_transcript,
        )

        text = TRANSCRIPT_PROMPT.format(transcript=format_transcript(list(history)))
        return [ModelRequest(parts=[UserPromptPart(text + prompt)])]
    return [*pair_tool_calls(history), ModelRequest(parts=[UserPromptPart(prompt)])]


_ANSWER_LINE = re.compile(r"^\s*(\d+)\s*[.):]\s?(.*)$")


def parse_answers(text: str, count: int) -> list[str]:
    """The answers of a numbered list; the first line of each number wins.
    A missing number is an empty answer."""
    found: dict[int, str] = {}
    for line in text.splitlines():
        match = _ANSWER_LINE.match(line)
        if match is None:
            continue
        n = int(match.group(1))
        if 1 <= n <= count and n not in found:
            found[n] = match.group(2).strip()
    return [found.get(n, "") for n in range(1, count + 1)]


async def answer(
    model: Model,
    history: Sequence[ModelMessage],
    questions: Sequence[Question],
    *,
    mode: str,
    batch: int,
) -> tuple[list[str], list[int]]:
    """The answers of the chat model, and the input tokens of each request."""
    answers: list[str] = []
    sizes: list[int] = []
    for start in range(0, len(questions), batch):
        chunk = questions[start : start + batch]
        response = await send(
            model, answer_messages(history, chunk, mode), None, ModelRequestParameters()
        )
        answers.extend(parse_answers(response.text or "", len(chunk)))
        sizes.append(response.usage.input_tokens)
    return answers, sizes


# Scoring


def normalise(text: str) -> str:
    """Case fold, drop quotes and backticks, thousands separators and
    trailing punctuation, and collapse white space."""
    text = unicodedata.normalize("NFKC", text).casefold().strip()
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"\s+", " ", text)
    while True:
        stripped = text.strip("`'\"* ").rstrip(".;,")
        if stripped == text:
            return text
        text = stripped


def score(expected: str, given: str) -> str:
    """``exact``, ``contains`` or ``none``. ``contains`` needs the fact at
    word boundaries and an answer not much longer than the fact."""
    want = normalise(expected)
    got = normalise(given)
    if not got or got == UNKNOWN.casefold():
        return "none"
    if got == want:
        return "exact"
    if len(got) <= len(want) + CONTAINS_SLACK and present(want, got):
        return "contains"
    return "none"


async def grade(model: Model, expected: str, given: str) -> bool:
    """The optional model grade: one request, YES or NO."""
    response = await send(
        model,
        [
            ModelRequest(
                parts=[
                    UserPromptPart(GRADE_PROMPT.format(expected=expected, answer=given))
                ]
            )
        ],
        None,
        ModelRequestParameters(),
    )
    return (response.text or "").strip().upper().startswith("YES")


# The evaluation


@dataclass(slots=True)
class Options:
    """The settings of one evaluation."""

    strategies: Sequence[str] = STRATEGIES
    target_tokens: int | None = None
    target_fraction: float = 0.5
    questions: int = 10
    seed: int = 0
    baseline: bool = True
    answer_mode: str = "native"
    answer_batch: int = DEFAULT_ANSWER_BATCH


def target_of(tokens: int, options: Options) -> int:
    if options.target_tokens is not None:
        return options.target_tokens
    return max(int(tokens * options.target_fraction), 1)


@dataclass(slots=True)
class QuestionRow:
    id: int
    fact: str
    kind: str
    source: str
    question: str
    answer: str = ""
    match: str = "none"
    graded: bool | None = None
    baseline_answer: str | None = None
    baseline_match: str | None = None


@dataclass(slots=True)
class Row:
    """The result of one strategy on one history."""

    history: str
    strategy: str
    tokens_before: int
    target_tokens: int
    tokens_after: int | None = None
    target_reached: bool | None = None
    messages_before: int = 0
    messages_after: int | None = None
    wall_seconds: float | None = None
    compaction: dict[str, Any] = field(default_factory=dict)
    run_usage: dict[str, int] = field(default_factory=dict)
    meter_matches_run_usage: bool | None = None
    removed_facts: int = 0
    questions: list[QuestionRow] = field(default_factory=list)
    recall: float | None = None
    graded_recall: float | None = None
    baseline_recall: float | None = None
    answer_input_tokens: list[int] = field(default_factory=list)
    evaluation: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def _recall(rows: Sequence[QuestionRow]) -> float | None:
    if not rows:
        return None
    return sum(r.match != "none" for r in rows) / len(rows)


async def evaluate_history(  # noqa: PLR0915
    history: History, models: Models, pricer: Pricer, options: Options
) -> list[Row]:
    """Run each strategy on one history and score its recall."""
    messages = history.messages
    before = estimate_token_count(messages)
    target = target_of(before, options)
    original_units = units(messages)
    ordered = order_facts(extract_facts(original_units), options.seed)
    eval_ledger = Ledger()
    bank = QuestionBank(models.question.metered("question", eval_ledger, pricer))
    rows: list[Row] = []
    for name in options.strategies:
        row = Row(history.id, name, before, target, messages_before=len(messages))
        rows.append(row)
        if before <= target:
            row.error = "history is under the target"
            continue
        ledger = Ledger()
        summary = models.summary.metered("summary", ledger, pricer)
        judge = (
            None
            if models.judge is None
            else models.judge.metered("judge", ledger, pricer)
        )
        run_usage = RunUsage()
        try:
            strategy = build_strategy(name, target, summary=summary, judge=judge)
            started = time.perf_counter()
            compacted = await compact_now(
                strategy,
                list(messages),
                model=models.chat.model,
                usage=run_usage,
            )
            row.wall_seconds = round(time.perf_counter() - started, 3)
        except Exception as err:
            row.error = f"{type(err).__name__}: {err}"
            row.compaction = ledger.totals()
            continue
        row.compaction = ledger.totals()
        row.run_usage = {
            "requests": run_usage.requests,
            "input_tokens": run_usage.input_tokens,
            "output_tokens": run_usage.output_tokens,
        }
        row.meter_matches_run_usage = (
            run_usage.input_tokens == row.compaction["input_tokens"]
            and run_usage.output_tokens == row.compaction["output_tokens"]
        )
        row.tokens_after = estimate_token_count(compacted)
        row.messages_after = len(compacted)
        row.target_reached = row.tokens_after <= target
        removed = removed_facts(ordered, kept_text(compacted))
        row.removed_facts = len(removed)
        row_ledger = Ledger()
        bank.model = models.question.metered("question", row_ledger, pricer)
        questions = await bank.pick(removed, options.questions)
        row.questions = [
            QuestionRow(q.id, q.fact, q.kind, q.source, q.text) for q in questions
        ]
        if questions:
            chat = models.chat.metered("answer", row_ledger, pricer)
            answers, sizes = await answer(
                chat,
                compacted,
                questions,
                mode=options.answer_mode,
                batch=options.answer_batch,
            )
            row.answer_input_tokens = sizes
            for q, given in zip(row.questions, answers, strict=True):
                q.answer = given
                q.match = score(q.fact, given)
            if models.grade is not None:
                grader = models.grade.metered("grade", row_ledger, pricer)
                for q in row.questions:
                    if q.match == "none" and normalise(q.answer) not in (
                        "",
                        UNKNOWN.casefold(),
                    ):
                        q.graded = await grade(grader, q.fact, q.answer)
                    else:
                        q.graded = q.match != "none"
        row.recall = _recall(row.questions)
        if models.grade is not None and row.questions:
            row.graded_recall = sum(bool(q.graded) for q in row.questions) / len(
                row.questions
            )
        row.evaluation = row_ledger.totals()
    if options.baseline:
        await _baseline(
            messages,
            rows,
            models=models,
            pricer=pricer,
            options=options,
            ledger=eval_ledger,
        )
    return rows


async def _baseline(  # noqa: PLR0913
    messages: list[ModelMessage],
    rows: Sequence[Row],
    *,
    models: Models,
    pricer: Pricer,
    options: Options,
    ledger: Ledger,
) -> None:
    """Answer all questions of the history on the full history: the recall
    ceiling of the chat model."""
    union: dict[int, Question] = {}
    for row in rows:
        for q in row.questions:
            union.setdefault(q.id, Question(q.id, q.fact, q.kind, q.source, q.question))
    if not union:
        return
    asked = list(union.values())
    chat = models.chat.metered("baseline", ledger, pricer)
    answers, _ = await answer(
        chat, messages, asked, mode=options.answer_mode, batch=options.answer_batch
    )
    by_id = dict(zip((q.id for q in asked), answers, strict=True))
    for row in rows:
        for q in row.questions:
            q.baseline_answer = by_id[q.id]
            q.baseline_match = score(q.fact, by_id[q.id])
        if row.questions:
            row.baseline_recall = sum(
                q.baseline_match != "none" for q in row.questions
            ) / len(row.questions)
    if rows:
        totals = ledger.totals()
        rows[0].evaluation = {**rows[0].evaluation, "history_shared": totals}


async def evaluate(
    histories: Sequence[History], models: Models, pricer: Pricer, options: Options
) -> list[Row]:
    rows: list[Row] = []
    for history in histories:
        print(f"history {history.id}", file=sys.stderr)
        rows.extend(await evaluate_history(history, models, pricer, options))
    return rows


# Output


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value:.0%}"


def _num(value: float | None, fmt: str = "{:,}") -> str:
    return "-" if value is None else fmt.format(value)


def _share(flags: Sequence[bool]) -> float | None:
    return sum(flags) / len(flags) if flags else None


def _mean(values: Iterable[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


_HEADER = (
    "| History | Tokens before | Target | Tokens after | Reached | "
    "Requests | Cost (USD) | Time (s) | Questions | Recall | Graded | Full history |"
)
_RULE = "|---|---:|---:|---:|:-:|---:|---:|---:|---:|---:|---:|---:|"


def _line(row: Row) -> str:
    if row.error is not None and row.tokens_after is None:
        return f"| {row.history} | {row.tokens_before:,} | {row.target_tokens:,} | " + (
            f"error: {row.error[:80]} |" + " - |" * 8
        )
    cost = row.compaction.get("cost_usd")
    unpriced = row.compaction.get("unpriced_requests", 0)
    cost_text = _num(cost, "{:.4f}") + (f" (+{unpriced} unpriced)" if unpriced else "")
    return (
        f"| {row.history} | {row.tokens_before:,} | {row.target_tokens:,} | "
        f"{_num(row.tokens_after)} | {'yes' if row.target_reached else 'no'} | "
        f"{row.compaction.get('requests', 0)} | {cost_text} | "
        f"{_num(row.wall_seconds, '{:.1f}')} | {len(row.questions)} | "
        f"{_pct(row.recall)} | {_pct(row.graded_recall)} | "
        f"{_pct(row.baseline_recall)} |"
    )


def report(rows: Sequence[Row], options: Options) -> str:
    """The Markdown report: a summary, then one table per strategy."""
    target = (
        f"{options.target_tokens:,} tokens"
        if options.target_tokens is not None
        else f"{options.target_fraction:.0%} of each history"
    )
    lines = [
        "# Compaction evaluation",
        "",
        f"Target: {target} (text estimate). "
        f"Questions per history: {options.questions}. "
        f"Seed: {options.seed}. Answer mode: {options.answer_mode}.",
        "",
        "Recall counts exact and contains matches. Graded adds the grade "
        "model's matches. Full history is the recall of the same questions "
        "on the uncompacted history.",
        "",
        "## Summary",
        "",
        "| Strategy | Histories | Mean kept | Reached | Mean cost (USD) | "
        "Mean time (s) | Questions | Recall | Graded | Full history |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in options.strategies:
        mine = [r for r in rows if r.strategy == name and r.tokens_after is not None]
        asked = [q for r in mine for q in r.questions]
        kept = _mean(
            r.tokens_after / r.tokens_before
            for r in mine
            if r.tokens_after is not None and r.tokens_before
        )
        graded = [bool(q.graded) for q in asked if q.graded is not None]
        base = [q.baseline_match != "none" for q in asked if q.baseline_match]
        cost = _mean(r.compaction.get("cost_usd") for r in mine)
        wall = _mean(r.wall_seconds for r in mine)
        lines.append(
            f"| {name} | {len(mine)} | {_pct(kept)} | "
            f"{sum(bool(r.target_reached) for r in mine)}/{len(mine)} | "
            f"{_num(cost, '{:.4f}')} | {_num(wall, '{:.1f}')} | {len(asked)} | "
            f"{_pct(_recall(asked))} | {_pct(_share(graded))} | "
            f"{_pct(_share(base))} |"
        )
    for name in options.strategies:
        lines += ["", f"## {name}", "", _HEADER, _RULE]
        lines += [_line(r) for r in rows if r.strategy == name]
    return "\n".join(lines) + "\n"


def write_output(out: Path, rows: Sequence[Row], options: Options) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(report(rows, options), encoding="utf-8")
    payload = {"options": asdict(options), "rows": [asdict(r) for r in rows]}
    (out / "rows.json").write_text(
        json.dumps(payload, indent=2, default=str), encoding="utf-8"
    )


# Command line


def _pricer(args: argparse.Namespace) -> Pricer:
    overrides: dict[str, Any] = {}
    if args.price_overrides:
        overrides = json.loads(Path(args.price_overrides).read_text(encoding="utf-8"))
    openrouter: dict[str, Any] = {}
    if args.openrouter_prices:
        openrouter = _fetch_openrouter_prices()
    return Pricer(PriceTable(overrides, openrouter))


def _fetch_openrouter_prices() -> dict[str, Any]:
    """The public OpenRouter price list (no key)."""
    import httpx2  # noqa: PLC0415
    from hagent_app.providers.openrouter_prices import (  # noqa: PLC0415
        parse_price_list,
    )

    base = ProvidersConfig().base_url("openrouter")
    response = httpx2.get(f"{base}/models", timeout=30)
    response.raise_for_status()
    return dict(parse_price_list(response.json()))


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate compaction strategies on recorded histories."
    )
    parser.add_argument("histories", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="output folder")
    parser.add_argument(
        "--strategies",
        default=",".join(STRATEGIES),
        help=f"comma list of {', '.join(STRATEGIES)}",
    )
    parser.add_argument("--chat-model", required=True, help="provider:model")
    parser.add_argument("--summary-model", required=True, help="provider:model")
    parser.add_argument("--judge-model", help="provider:model (relevance)")
    parser.add_argument("--question-model", help="default: the summary model")
    parser.add_argument("--grade-model", help="optional model-graded fallback")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--target-tokens", type=int)
    target.add_argument("--target-fraction", type=float, default=0.5)
    parser.add_argument("--questions", type=int, default=10)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--last", type=int, default=1, help="newest runs per store (0: all)"
    )
    parser.add_argument(
        "--no-baseline", action="store_true", help="skip the full-history answers"
    )
    parser.add_argument(
        "--answer-mode", choices=("native", "transcript"), default="native"
    )
    parser.add_argument("--answer-batch", type=int, default=DEFAULT_ANSWER_BATCH)
    parser.add_argument("--price-overrides", help="JSON file, as the app option")
    parser.add_argument(
        "--openrouter-prices",
        action="store_true",
        help="fetch the public OpenRouter price list",
    )
    return parser.parse_args(argv)


def options_of(args: argparse.Namespace) -> Options:
    strategies = tuple(s.strip() for s in args.strategies.split(",") if s.strip())
    unknown = [s for s in strategies if s not in STRATEGIES]
    if unknown:
        msg = f"unknown strategies: {', '.join(unknown)}"
        raise SystemExit(msg)
    return Options(
        strategies=strategies,
        target_tokens=args.target_tokens,
        target_fraction=args.target_fraction,
        questions=args.questions,
        seed=args.seed,
        baseline=not args.no_baseline,
        answer_mode=args.answer_mode,
        answer_batch=args.answer_batch,
    )


def models_of(
    args: argparse.Namespace, build: Callable[[str], Model] | None = None
) -> Models:
    """The models of the arguments. ``build`` replaces ``build_model`` (a
    test seam)."""
    build = build or build_model
    summary = ModelSpec(args.summary_model, build(args.summary_model))
    return Models(
        chat=ModelSpec(args.chat_model, build(args.chat_model)),
        summary=summary,
        question=(
            ModelSpec(args.question_model, build(args.question_model))
            if args.question_model
            else summary
        ),
        judge=(
            ModelSpec(args.judge_model, build(args.judge_model))
            if args.judge_model
            else None
        ),
        grade=(
            ModelSpec(args.grade_model, build(args.grade_model))
            if args.grade_model
            else None
        ),
    )


async def main(
    argv: Sequence[str] | None = None, build: Callable[[str], Model] | None = None
) -> int:
    args = parse_args(argv)
    options = options_of(args)
    if (
        any(s.startswith("relevance") for s in options.strategies)
        and not args.judge_model
    ):
        msg = "the relevance strategies need --judge-model"
        raise SystemExit(msg)
    histories = await load_histories(args.histories, args.last)
    rows = await evaluate(histories, models_of(args, build), _pricer(args), options)
    write_output(args.out, rows, options)
    print(f"wrote {args.out / 'report.md'} and {args.out / 'rows.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
