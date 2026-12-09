"""Compare reset and on-demand summary at recorded compaction points (TASK-195).

This is a development script. The app does not import it. It reuses the
facts, the questions and the scores of ``compaction_eval.py`` (TASK-122).

Run it from the repository root, with an Anthropic key in the environment
(``HAGENT_ANTHROPIC_API_KEY`` or ``ANTHROPIC_API_KEY``):

    uv run --directory app python ../scripts/compaction_compare.py \\
        /path/to/brain/.hagent/history \\
        --chat-model anthropic:claude-opus-5-5 \\
        --question-model anthropic:claude-haiku-5-5 \\
        --points first --questions 10 --out /tmp/compaction-compare

TASK-213 runs this command on the live histories. Keep the output and the
histories out of the repository.

Terms:

- **Compaction point**: a reset that a code turn made (``ResetCompaction``,
  TASK-167). The steps file of the run (``compacted-steps.jsonl``, TASK-116)
  holds one line for each reset: the messages of the turn that the reset
  removed.
- **History at a point**: the history before the reset, as the script
  rebuilds it: the final snapshot of the previous run, the prompt of the
  turn, and the removed messages of each reset of the turn up to the point.
  The rebuild has no reset before the point, and it lacks the newest
  messages that the reset kept, so it is a close copy, not the exact
  history. Both strategies get the same history. ``--points first`` (the
  default) uses only the first reset of each turn, where the rebuild is
  closest to the real history.
- **Strategy**: ``reset`` is the app reset (``StepsResetCompaction`` with
  the settings of a code turn: the newest 2 messages, the notice that points
  at the work log). ``summary`` is the on-demand compaction of the chat
  model (``Model.compact_messages``: the Anthropic ``compaction`` parameter,
  or the OpenAI compaction endpoint). It needs a chat model that compacts on
  demand.
- **Work log**: the entries of ``work-log.jsonl`` of the runs of the store
  up to the point: the entries of earlier runs, and the entries of the turn
  up to the newest tool call of the history at the point. The answer run
  gets ``search_work_log`` and ``read_work_log`` on these entries
  (``--no-work-log``: no tools). The run records nothing in the log.
- **Questions**: from the facts that both strategies removed (a fact that
  the kept text of either strategy holds does not count), so both
  strategies answer the same questions. The question model writes them
  once for each point.
- **Recall**: the share of questions that the chat model answers correctly
  after the compaction, with the work log tools. The baseline answers the
  same questions on the full history at the point (``--no-baseline`` to
  skip).
- **Cost**: the compaction cost is the metered cost of the compaction
  requests (the reset makes none). The next turn cost is the price of the
  compacted context as one cache write of the chat model, at the cache
  lifetime of ``--cache-lifetime`` (default: the provider default). The
  answer cost is the metered cost of the answer run. The script runs offline
  on a cold cache: the live cache read of a compaction request is TASK-213.

It writes ``report.md`` and ``rows.json`` to ``--out`` after each point, so
a failure keeps the rows of the earlier points. A failure of the question
model or of the baseline run goes into ``point_error`` of the rows of its
point. An Anthropic compaction request sends ``max_tokens``
(``--compaction-max-tokens``, the app default), as the app does.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from hagent_app.code.compaction_steps import STEPS_FILE, StepsResetCompaction
from hagent_app.code.conversation import RESET_KEEP_MESSAGES
from hagent_app.code.work_log import WORK_LOG_FILE, read_entries
from hagent_app.providers.anthropic_model import output_limit
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.config import ProvidersConfig
from hagent_app.providers.errors import PriceUnknownError
from hagent_app.providers.prices import TokenUsage
from pydantic_ai import Agent
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestContext, ModelRequestParameters
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits
from pydantic_ai_harness.compaction import compact_now, estimate_token_count
from pydantic_ai_harness.step_persistence import FileStepStore
from pydantic_ai_harness.work_log import WorkLog, WorkLogEntry, WorkLogRecord

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compaction_eval as ce

STRATEGIES = ("reset", "summary")
# The conversation ID of the answer runs (the work log of a point).
LOG_ID = "compaction-compare"
# Tool calls of one answer run: a search and a read for each question,
# plus this slack.
ANSWER_TOOL_CALL_SLACK = 3

ANSWER_PROMPT = """\
Answer each question below about the earlier work of this conversation. \
The history may be shorter than the work: use search_work_log and \
read_work_log to find what the history no longer holds. For each question, \
give only the exact value (a path, an identifier, a number or an error \
text), with no explanation. End with one line per question, as `N. value`. \
When you cannot find the answer, write `N. UNKNOWN`.

{questions}"""


# Points


@dataclass(slots=True)
class Point:
    """The history at one compaction point and its work log."""

    id: str
    messages: list[ModelMessage]
    work_log: list[WorkLogEntry]


def _steps(run_dir: Path) -> list[list[ModelMessage]]:
    path = run_dir / STEPS_FILE
    if not path.is_file():
        return []
    return [
        ce._validate(json.loads(line))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _prompt(messages: Sequence[ModelMessage], run_id: str) -> ModelRequest | None:
    """The first request of the run with a user prompt, with only its user
    prompts and its instructions."""
    for message in messages:
        if not isinstance(message, ModelRequest) or message.run_id != run_id:
            continue
        prompts = [p for p in message.parts if isinstance(p, UserPromptPart)]
        if prompts:
            return ModelRequest(
                parts=prompts, instructions=message.instructions, run_id=run_id
            )
    return None


def _work_log(root: Path) -> list[WorkLogEntry]:
    """Every work log entry of the runs of ``root``, in ``seq`` order."""
    entries: list[WorkLogEntry] = []
    for path in sorted(root.glob(f"*/{WORK_LOG_FILE}")):
        entries.extend(read_entries(path))
    return sorted(entries, key=lambda e: e["seq"])


def _calls(messages: Sequence[ModelMessage]) -> set[str]:
    return {
        part.tool_call_id
        for message in messages
        if isinstance(message, ModelResponse)
        for part in message.parts
        if isinstance(part, ToolCallPart)
    }


def log_until(
    entries: Sequence[WorkLogEntry], run_id: str, messages: Sequence[ModelMessage]
) -> list[WorkLogEntry]:
    """The entries before the point: the entries of other runs with a lower
    ``seq`` than the first entry of the run, and the entries of the run up
    to the newest one of a tool call of ``messages``."""
    calls = _calls(messages)
    own = [e for e in entries if e["run_id"] == run_id]
    start = min((e["seq"] for e in own), default=None)
    cut = max(
        (e["seq"] for e in own if e["tool_call_id"] in calls),
        default=(start - 1) if start is not None else None,
    )
    out = []
    for entry in entries:
        if entry["run_id"] == run_id:
            if cut is not None and entry["seq"] <= cut:
                out.append(entry)
        elif start is None or entry["seq"] < start:
            out.append(entry)
    return out


async def load_points(root: Path, *, every: bool, last: int) -> list[Point]:
    """The compaction points of the history store at ``root`` (a step store
    folder, or a brain folder with ``.hagent/history``)."""
    if (root / ".hagent" / "history").is_dir():
        root = root / ".hagent" / "history"
    store = FileStepStore(root, media_store=None)
    runs = await store.list_runs()
    entries = _work_log(root)
    points: list[Point] = []
    previous: list[ModelMessage] = []
    for record in runs:
        rid = record.run_id
        snapshot = await store.latest_snapshot(run_id=rid, include_interrupted=True)
        lines = _steps(root / rid)
        if snapshot is not None and lines:
            prompt = _prompt(snapshot.messages, rid)
            head = [*previous, *([prompt] if prompt is not None else [])]
            removed: list[ModelMessage] = []
            for k, line in enumerate(lines, 1):
                removed.extend(line)
                if every or k == 1:
                    messages = ce.pair_tool_calls([*head, *removed])
                    points.append(
                        Point(
                            f"{root.name}/{rid}#{k}",
                            messages,
                            log_until(entries, rid, messages),
                        )
                    )
        if snapshot is not None:
            previous = list(snapshot.messages)
    return points[-last:] if last > 0 else points


# Strategies


@dataclass
class FrozenWorkLogStore:
    """A work log store with fixed entries: a read gives them, an append
    keeps nothing (the answer run must not change the log)."""

    entries: list[WorkLogEntry]

    async def append(self, log_id: str, record: WorkLogRecord) -> int:
        del log_id, record
        return len(self.entries) + 1

    async def read(
        self, log_id: str, start: int = 1, stop: int | None = None
    ) -> list[WorkLogEntry]:
        del log_id
        return [
            e
            for e in self.entries
            if start <= e["seq"] and (stop is None or e["seq"] < stop)
        ]

    def locate(self, log_id: str) -> str | None:
        del log_id
        return None


def effective(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """The messages that a request sends: from the newest response with a
    ``CompactionPart`` on (the provider drops the messages before it)."""
    for i in range(len(messages) - 1, -1, -1):
        message = messages[i]
        if isinstance(message, ModelResponse) and any(
            isinstance(p, CompactionPart) for p in message.parts
        ):
            return list(messages[i:])
    return list(messages)


def kept(messages: Sequence[ModelMessage]) -> str:
    """The kept text after a compaction: no summary and no notice text of
    the strategy counts."""
    out = []
    for message in effective(messages):
        parts = [p for p in message.parts if not isinstance(p, CompactionPart)]
        if parts:
            out.append(_with_parts(message, parts))
    return ce.kept_text(out)


def _with_parts(message: ModelMessage, parts: list[Any]) -> ModelMessage:
    if isinstance(message, ModelRequest):
        return ModelRequest(
            parts=parts, instructions=message.instructions, run_id=message.run_id
        )
    return ModelResponse(parts=parts, model_name=message.model_name)


async def run_reset(
    messages: list[ModelMessage], log: FrozenWorkLogStore
) -> list[ModelMessage]:
    """The app reset of a code turn, with no trigger (``compact_now``)."""
    strategy = StepsResetCompaction(
        WorkLog(log),
        keep_messages=RESET_KEEP_MESSAGES,
        keep_user_prompts=False,
    )
    return await compact_now(
        strategy, list(messages), model="test", conversation_id=LOG_ID
    )


def compaction_settings(spec: str, max_tokens: int | None) -> ModelSettings | None:
    """The settings of a compaction request of the chat model of ``spec``.
    An ``anthropic`` model sends ``max_tokens`` as the app does
    (``compaction_max_output_tokens``, cut to the model maximum)."""
    provider, model = ce.parse_model_spec(spec)
    if provider != "anthropic" or max_tokens is None:
        return None
    return {"max_tokens": output_limit(model, max_tokens)}


async def run_summary(
    model: Model,
    messages: list[ModelMessage],
    settings: ModelSettings | None = None,
) -> list[ModelMessage]:
    """The on-demand compaction of ``model``: the history and the summary
    response."""
    params = ModelRequestParameters()
    prepared = ce.pair_tool_calls(model.prepare_messages(list(messages), params))
    response = await model.compact_messages(
        ModelRequestContext(
            model=model,
            messages=prepared,
            model_settings=settings,
            model_request_parameters=params,
        )
    )
    return [*messages, response]


# Answers


async def answer_with_log(
    model: Model,
    history: Sequence[ModelMessage],
    questions: Sequence[ce.Question],
    log: FrozenWorkLogStore | None,
) -> tuple[list[str], int]:
    """The answers of one agent run on ``history`` with the work log
    tools, and the count of tool calls of the run."""
    listed = "\n".join(f"{n}. {q.text}" for n, q in enumerate(questions, 1))
    agent: Agent[None, str] = Agent(
        model,
        capabilities=[WorkLog(log)] if log is not None else [],
    )
    limit = 2 * len(questions) + ANSWER_TOOL_CALL_SLACK
    result = await agent.run(
        ANSWER_PROMPT.format(questions=listed),
        message_history=ce.pair_tool_calls(history),
        conversation_id=LOG_ID,
        usage_limits=UsageLimits(tool_calls_limit=limit),
    )
    calls = sum(
        isinstance(p, ToolCallPart)
        for m in result.new_messages()
        if isinstance(m, ModelResponse)
        for p in m.parts
    )
    return ce.parse_answers(result.output, len(questions)), calls


# The comparison


@dataclass(slots=True)
class Options:
    strategies: Sequence[str] = STRATEGIES
    questions: int = 10
    seed: int = 0
    baseline: bool = True
    work_log: bool = True
    cache_lifetime: str | None = None
    # The ``max_tokens`` of an Anthropic compaction request (the app
    # setting ``compaction_max_output_tokens``).
    compaction_max_tokens: int | None = ProvidersConfig().compaction_max_output_tokens


@dataclass(slots=True)
class Row:
    """One strategy at one point."""

    point: str
    strategy: str
    tokens_before: int
    messages_before: int
    work_log_entries: int
    tokens_after: int | None = None
    messages_after: int | None = None
    wall_seconds: float | None = None
    compaction: dict[str, Any] = field(default_factory=dict)
    next_turn_usd: float | None = None
    questions: list[ce.QuestionRow] = field(default_factory=list)
    recall: float | None = None
    baseline_recall: float | None = None
    answer: dict[str, Any] = field(default_factory=dict)
    answer_tool_calls: int = 0
    error: str | None = None
    # A failure of the question model or of the baseline run of the point.
    point_error: str | None = None


def next_turn_usd(
    pricer: ce.Pricer, spec: str, tokens: int, lifetime: str | None
) -> float | None:
    """The price of ``tokens`` of context as one cache write of the chat
    model of ``spec`` (the first request of the next turn on a cold
    cache)."""
    provider, model = ce.parse_model_spec(spec)
    cache = CacheTable().resolve(provider, model, lifetime)
    usage = TokenUsage(input_tokens=tokens, cache_write_tokens=tokens)
    if cache is None:
        usage = TokenUsage(input_tokens=tokens)
    try:
        return float(pricer.table.cost(provider, model, usage, cache).usd)
    except PriceUnknownError:
        return None


async def _compact(  # noqa: PLR0913 - keyword-only parts
    row: Row,
    point: Point,
    log: FrozenWorkLogStore,
    *,
    models: ce.Models,
    pricer: ce.Pricer,
    options: Options,
) -> list[ModelMessage] | None:
    """Run the strategy of ``row`` at ``point``. ``None`` after a failure
    (the row records it)."""
    ledger = ce.Ledger()
    started = time.perf_counter()
    try:
        if row.strategy == "reset":
            out = await run_reset(point.messages, log)
        else:
            chat = models.chat.metered("compaction", ledger, pricer)
            settings = compaction_settings(
                models.chat.spec, options.compaction_max_tokens
            )
            out = await run_summary(chat, point.messages, settings)
    except Exception as err:
        row.error = f"{type(err).__name__}: {err}"
        row.compaction = ledger.totals()
        return None
    row.wall_seconds = round(time.perf_counter() - started, 3)
    row.compaction = ledger.totals()
    sent = effective(out)
    row.tokens_after = estimate_token_count(sent)
    row.messages_after = len(sent)
    row.next_turn_usd = next_turn_usd(
        pricer, models.chat.spec, row.tokens_after, options.cache_lifetime
    )
    return out


async def _answer(  # noqa: PLR0913 - keyword-only parts
    row: Row,
    out: list[ModelMessage],
    questions: Sequence[ce.Question],
    tools: FrozenWorkLogStore | None,
    *,
    models: ce.Models,
    pricer: ce.Pricer,
) -> None:
    """Answer ``questions`` after the compaction of ``row`` and score them."""
    row.questions = [
        ce.QuestionRow(q.id, q.fact, q.kind, q.source, q.text) for q in questions
    ]
    ledger = ce.Ledger()
    chat = models.chat.metered("answer", ledger, pricer)
    try:
        answers, row.answer_tool_calls = await answer_with_log(
            chat, out, questions, tools
        )
    except Exception as err:
        row.error = f"answer: {type(err).__name__}: {err}"
        row.answer = ledger.totals()
        return
    row.answer = ledger.totals()
    for q, given in zip(row.questions, answers, strict=True):
        q.answer = given
        q.match = ce.score(q.fact, given)
    row.recall = ce._recall(row.questions)


async def compare_point(
    point: Point, models: ce.Models, pricer: ce.Pricer, options: Options
) -> list[Row]:
    """Run each strategy at one point and score the recall with the work
    log."""
    messages = point.messages
    before = estimate_token_count(messages)
    log = FrozenWorkLogStore(point.work_log)
    rows: list[Row] = []
    compacted: dict[str, list[ModelMessage]] = {}
    for name in options.strategies:
        row = Row(point.id, name, before, len(messages), len(point.work_log))
        rows.append(row)
        out = await _compact(
            row, point, log, models=models, pricer=pricer, options=options
        )
        if out is not None:
            compacted[name] = out
    ordered = ce.order_facts(ce.extract_facts(ce.units(messages)), options.seed)
    removed = [
        fact
        for fact in ordered
        if all(not ce.present(fact.value, kept(out)) for out in compacted.values())
    ]
    eval_ledger = ce.Ledger()
    bank = ce.QuestionBank(models.question.metered("question", eval_ledger, pricer))
    questions: list[ce.Question] = []
    if compacted:
        try:
            questions = list(await bank.pick(removed, options.questions))
        except Exception as err:
            _point_error(rows, f"questions: {type(err).__name__}: {err}")
    tools = log if options.work_log else None
    for row in rows:
        out = compacted.get(row.strategy)
        if out is not None and questions:
            await _answer(row, out, questions, tools, models=models, pricer=pricer)
    if options.baseline and questions:
        chat = models.chat.metered("baseline", eval_ledger, pricer)
        try:
            answers, _ = await answer_with_log(chat, messages, questions, tools)
        except Exception as err:
            # The full history at a point is near the context window, so
            # the provider can refuse it.
            _point_error(rows, f"baseline: {type(err).__name__}: {err}")
            return rows
        for row in rows:
            for q, given in zip(row.questions, answers, strict=False):
                q.baseline_answer = given
                q.baseline_match = ce.score(q.fact, given)
            if row.questions:
                row.baseline_recall = sum(
                    q.baseline_match != "none" for q in row.questions
                ) / len(row.questions)
    return rows


def _point_error(rows: Sequence[Row], text: str) -> None:
    for row in rows:
        row.point_error = text


async def compare(
    points: Sequence[Point],
    models: ce.Models,
    pricer: ce.Pricer,
    options: Options,
    out: Path | None = None,
) -> list[Row]:
    """Each point in turn. With ``out``, the output is written after each
    point, so a failure keeps the rows of the earlier points."""
    rows: list[Row] = []
    for point in points:
        print(f"point {point.id}", file=sys.stderr)
        rows.extend(await compare_point(point, models, pricer, options))
        if out is not None:
            write_output(out, rows, options)
    return rows


# Output


def _usd(value: float | None) -> str:
    return "-" if value is None else f"{value:.4f}"


def report(rows: Sequence[Row], options: Options) -> str:
    """The Markdown report: one summary line for each strategy, then one
    table for each strategy."""
    lines = [
        "# Compaction comparison: reset against on-demand summary",
        "",
        f"Questions per point: {options.questions}. Work log tools: "
        f"{'yes' if options.work_log else 'no'}. Cache lifetime of the next "
        f"turn: {options.cache_lifetime or 'provider default'}.",
        "",
        "| Strategy | Points | Errors | Mean tokens after | Recall | Baseline |"
        " Compaction USD | Next turn USD | Answer USD |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name in options.strategies:
        own = [r for r in rows if r.strategy == name]
        ok = [r for r in own if r.error is None]
        scored = [q for r in ok for q in r.questions]
        lines.append(
            f"| {name} | {len(own)} | {len(own) - len(ok)} | "
            f"{ce._num(ce._mean(r.tokens_after for r in ok), '{:,.0f}')} | "
            f"{ce._pct(ce._recall(scored))} | "
            f"{ce._pct(_baseline(scored))} | "
            f"{_usd(sum(r.compaction.get('cost_usd', 0.0) for r in own))} | "
            f"{_usd(_total(r.next_turn_usd for r in ok))} | "
            f"{_usd(sum(r.answer.get('cost_usd', 0.0) for r in own))} |"
        )
    for name in options.strategies:
        lines += [
            "",
            f"## {name}",
            "",
            "| Point | Tokens before | Tokens after | Recall | Baseline |"
            " Compaction USD | Next turn USD | Tool calls | Error |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            if r.strategy != name:
                continue
            lines.append(
                f"| {r.point} | {r.tokens_before:,} | "
                f"{ce._num(r.tokens_after)} | {ce._pct(r.recall)} | "
                f"{ce._pct(r.baseline_recall)} | "
                f"{_usd(r.compaction.get('cost_usd'))} | {_usd(r.next_turn_usd)} | "
                f"{r.answer_tool_calls} | {r.error or r.point_error or ''} |"
            )
    return "\n".join(lines) + "\n"


def _baseline(rows: Sequence[ce.QuestionRow]) -> float | None:
    marks = [q.baseline_match for q in rows if q.baseline_match is not None]
    return None if not marks else sum(m != "none" for m in marks) / len(marks)


def _total(values: Any) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def write_output(out: Path, rows: Sequence[Row], options: Options) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(report(rows, options), encoding="utf-8")
    (out / "rows.json").write_text(
        json.dumps([asdict(r) for r in rows], indent=2), encoding="utf-8"
    )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare reset and on-demand summary at compaction points."
    )
    parser.add_argument("history", type=Path, help="history store or brain folder")
    parser.add_argument("--out", type=Path, required=True, help="output folder")
    parser.add_argument(
        "--strategies",
        default=",".join(STRATEGIES),
        help=f"comma list of {', '.join(STRATEGIES)}",
    )
    parser.add_argument("--chat-model", required=True, help="provider:model")
    parser.add_argument("--question-model", help="default: the chat model")
    parser.add_argument(
        "--points",
        choices=("first", "all"),
        default="first",
        help="the first reset of each turn, or each reset",
    )
    parser.add_argument("--last", type=int, default=0, help="newest points (0: all)")
    parser.add_argument("--questions", type=int, default=10)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--no-baseline", action="store_true")
    parser.add_argument("--no-work-log", action="store_true")
    parser.add_argument("--cache-lifetime", help="for example 5m or 1h")
    parser.add_argument(
        "--compaction-max-tokens",
        type=int,
        default=ProvidersConfig().compaction_max_output_tokens,
        help="max_tokens of an Anthropic compaction (app default)",
    )
    parser.add_argument("--price-overrides", help="JSON file, as the app option")
    parser.add_argument("--openrouter-prices", action="store_true")
    return parser.parse_args(argv)


def options_of(args: argparse.Namespace) -> Options:
    strategies = tuple(s.strip() for s in args.strategies.split(",") if s.strip())
    unknown = [s for s in strategies if s not in STRATEGIES]
    if unknown:
        msg = f"unknown strategies: {', '.join(unknown)}"
        raise SystemExit(msg)
    return Options(
        strategies=strategies,
        questions=args.questions,
        seed=args.seed,
        baseline=not args.no_baseline,
        work_log=not args.no_work_log,
        cache_lifetime=args.cache_lifetime,
        compaction_max_tokens=args.compaction_max_tokens,
    )


async def main(
    argv: Sequence[str] | None = None, build: Callable[[str], Model] | None = None
) -> int:
    args = parse_args(argv)
    options = options_of(args)
    build = build or ce.build_model
    chat = ce.ModelSpec(args.chat_model, build(args.chat_model))
    question = (
        ce.ModelSpec(args.question_model, build(args.question_model))
        if args.question_model
        else chat
    )
    models = ce.Models(chat=chat, summary=chat, question=question)
    points = await load_points(args.history, every=args.points == "all", last=args.last)
    rows = await compare(points, models, ce._pricer(args), options, out=args.out)
    write_output(args.out, rows, options)
    print(f"wrote {args.out / 'report.md'} and {args.out / 'rows.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
