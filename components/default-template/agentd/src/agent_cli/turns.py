"""One run of the Pydantic AI agent for one inbox item."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sys
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Any, TypeIs

from pydantic_ai import Agent, RunContext, StructuredDict, Tool, capture_run_messages
from pydantic_ai.exceptions import ModelHTTPError, UserError
from pydantic_ai.messages import (
    AgentStreamEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import UsageLimits

from agent_cli import metadata
from agent_cli.answer import Answer
from agent_cli.args import Reply
from agent_cli.channel import (
    ROOM_KINDS,
    Channel,
    ChannelError,
    ChannelUnavailableError,
    Item,
)
from agent_cli.check import must_read
from agent_cli.context import FILE_VAR, ContextFile
from agent_cli.controls import chosen, pick
from agent_cli.delivery import (
    CALLER,
    DELIVERED,
    MADE,
    NOWHERE,
    READY,
    Delivery,
)
from agent_cli.files import attach_file, reply, show_file
from agent_cli.history import (
    Briefs,
    RoomReads,
    after_cut,
    after_failure,
    after_stop,
    closed,
    cut_off,
    open_turn,
)
from agent_cli.journal import log_cause
from agent_cli.meter import RULE, Meter, context_window
from agent_cli.models import (
    BlockedError,
    CallState,
    NoModelError,
    above_budget,
    budget_spent,
    cache_mark,
    call_cause,
    call_refused,
    call_state,
    error_text,
    has_cap,
    portable,
    run_settings,
)
from agent_cli.prompts import prompt
from agent_cli.record import (
    Record,
    Recorder,
    bring_files,
    end_event,
)
from agent_cli.replies import (
    MAX_ITEM_TEXT,
    PROMPT,
    CallerAnswer,
    NoAnswer,
    answer_at,
    default_applies,
    person_waits,
    place_of,
)
from agent_cli.rescue import (
    ALSO_NEW,
    CAUSES,
    SHORT_PROMPT,
    Rescue,
    Step,
    fault_of,
    filtered,
    named,
)
from agent_cli.rooms import RoomView, look
from agent_cli.settings import Settings
from agent_cli.spending import MeteredModel, Spending, price_of
from agent_cli.store import (
    DEFAULT_INBOX,
    FINISHED,
    TURN_FAILED,
    InboxFiles,
    Session,
)
from agent_cli.terminal import Front
from agent_cli.tools import (
    QUIET_OUTPUT,
    REPLY_OUTPUT,
    SHELL,
    EmptyEnd,
    Steps,
    Turn,
    forget_jobs,
    workspace,
)
from agent_cli.waits import last_write
from agent_cli.ways import instructions_of, way_of

log = logging.getLogger(__name__)

MAX_CAUSE = 500
# The tries for a result that the schema of the caller refuses.
RESULT_TRIES = 3
# No day can pay the call.
SMALL_BUDGET = (
    "I could not finish {what}. The budget of a day is too small for this model: one"
    " call needs more than the whole budget. Raise the daily budget of this agent, or"
    " choose a cheaper model."
)
# The answer stopped at the output limit.
CUT = "the answer reached the output limit, so its end is missing"
# What the history holds in place of the content that the provider refused.
NO_PROMPT = (
    "[The model provider refused the text of this inbox item ({kind} {id}), so"
    " this history does not have it.]"
)
NO_OUTPUTS = (
    "The provider refused a later call of this turn, so this history does not"
    " have my last tool calls and their results. I can have used tools before that."
)
# For a turn with a model or an effort that the operator chose for its message.
HISTORY_STAYS = (
    "The cause can be the model or the effort that you chose for this message. The"
    " earlier chat did not change. Choose another one in the message box, and send the"
    " message again."
)
# The same, but the provider refused a later call: tools of the turn can have run.
WORK_STAYS = (
    "The cause can be the model or the effort that you chose for this message. The"
    " earlier chat did not change. But I already did a part of the work for this"
    " message, and it stays done. Look at it before you send the message again with"
    " another choice: else the same work can happen twice."
)
# The prompt of a turn that the history does not have, because the process died.
LEARNED = (
    "[The {kind} {id}. The process stopped at the end of its turn {turn}, so this"
    " history has only my answer. The folder of the turn has its steps.]"
)


def starter_instructions(path: Path | None) -> str:
    """The starter instructions: the file in the machine, else the
    packaged text. No text without a path."""
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return resources.files("agent_cli").joinpath("instructions.md").read_text()


class TurnOverError(TimeoutError):
    """The time limit of the turn is over."""


@asynccontextmanager
async def _in_time(turn: Turn) -> AsyncIterator[None]:
    """Keep the time limit of ``turn``. A ``TimeoutError`` of one step is no
    ``TurnOverError``."""
    limit = asyncio.timeout_at(turn.deadline)
    try:
        async with limit:
            yield
    except TimeoutError as err:
        if limit.expired():
            raise TurnOverError from err
        raise


class CutError(Exception):
    """An answer that stopped at the output limit."""


def cause_of(err: BaseException) -> str:
    """The cause of a failed run, for the trace and the state of the agent. It can have
    the text of a provider, so no answer and no history gets it (``_told_cause``)."""
    if isinstance(err, TurnOverError):
        return "the turn took too long"
    if isinstance(err, TimeoutError):
        return f"one step took too long: {err}".rstrip(": ")[:MAX_CAUSE]
    if isinstance(err, ModelHTTPError):
        text = error_text(err) or err
        return f"the model call failed ({err.status_code}): {text}"[:MAX_CAUSE]
    return f"{err or type(err).__name__}"[:MAX_CAUSE]


def _told_cause(err: BaseException) -> str:
    """The cause for the operator and for the history. The text of a provider can quote
    what the provider blocks, so each of its errors has a text of this program."""
    if fault := fault_of(err):
        return CAUSES[fault]
    call = err.__cause__ if isinstance(err, BlockedError) else err
    if isinstance(call, ModelHTTPError):
        return f"the model call failed ({call.status_code}): {call_cause(call)}"
    return cause_of(err)


def _only(
    *, tool: bool
) -> Callable[[RunContext[Any], ToolDefinition], ToolDefinition | None]:
    """Offer a tool only with the way ``tool``, or only with the other ones. Each turn
    of a session offers the same tools, so the prompt cache stays."""

    def prepare(ctx: RunContext[Any], found: ToolDefinition) -> ToolDefinition | None:
        return found if (ctx.deps.way == "tool") is tool else None

    return prepare


def build_agent() -> Agent[Turn, str]:
    return Agent(
        name="agentd",
        deps_type=Turn,
        # One file after the other: the answer keeps their order and their limit.
        tools=[
            attach_file,
            Tool[Turn](show_file, sequential=True, prepare=_only(tool=False)),
            Tool[Turn](reply, sequential=True, prepare=_only(tool=True)),
        ],
        retries=2,
        capabilities=[SHELL, Steps(), EmptyEnd()],
    )


@dataclass(frozen=True, slots=True)
class Basis:
    """What a run starts from: ``GET /self`` and the brief."""

    facts: Mapping[str, Any]
    brief: str


@dataclass(frozen=True, slots=True)
class ChatRun:
    """How a turn of the chat ended. ``lost`` is the text for the operator when a new
    context started and no file tells it yet."""

    said: Any
    messages: list[ModelMessage]
    lost: str = ""
    error: Exception | None = None


@dataclass(frozen=True, slots=True)
class Ending:
    """How a finished turn ends. ``speaks``: somebody gets a text. ``failure`` is the
    last part of the text of a failed turn, and ``reason`` its cause. ``messages`` is
    the new history; ``None`` keeps the saved one. ``lost`` is as in ``ChatRun``."""

    speaks: bool
    failure: str = ""
    reason: str | None = None
    messages: list[ModelMessage] | None = None
    lost: str = ""


def _output(data: Mapping[str, Any]) -> tuple[Any, bool]:
    """The output type of an invocation, and true when the model must write
    the result as JSON text."""
    schema = data.get("result_schema")
    if schema is None:
        return str, False
    if (
        isinstance(schema, Mapping)
        and schema.get("type") == "object"
        and not _open(schema)
    ):
        try:
            return StructuredDict(dict(schema), name="result"), False
        except UserError as err:
            log.info("the result schema goes into the prompt: %s", log_cause(err))
    return str, True


def _open(schema: Any) -> bool:
    """True when a part of ``schema`` permits a property that it does not name,
    or a value of any type. Pydantic AI closes such a part for an Anthropic
    model, so the model can return only ``{}`` there. It also fails for a part
    with a list of types."""
    if not isinstance(schema, Mapping):
        return schema is not False
    kind = schema.get("type")
    if kind is None:
        others = {"$ref", "enum", "const", "anyOf", "oneOf", "allOf"}
        if not schema.keys() & others:
            return True
    elif not isinstance(kind, str):
        return True
    if kind == "object" and (
        schema.get("additionalProperties", not schema.get("properties")) is not False
        or "patternProperties" in schema
    ):
        return True
    parts = [schema.get("items", True)] if kind == "array" else []
    # ``StructuredDict`` refuses a schema with a wrong form.
    for key in ("properties", "$defs", "definitions"):
        if isinstance(named := schema.get(key), Mapping):
            parts += named.values()
    for key in ("anyOf", "oneOf", "allOf"):
        if isinstance(listed := schema.get(key), list):
            parts += listed
    return any(_open(part) for part in parts)


def _json(text: str) -> Any:
    """The JSON value in ``text``. A model can put it into a code block."""
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[-1].rsplit("```", 1)[0]
    return json.loads(body)


class Turns:
    """Runs the agent. ``models`` makes the model of a key. The history is the one of
    ``session``, and ``inbox`` has the answers that did not arrive yet."""

    def __init__(  # noqa: PLR0913 - the parts of an agent
        self,
        settings: Settings,
        channel: Channel,
        models: Callable[[str], Model],
        session: Session,
        inbox: InboxFiles,
        *,
        front: Front | None = None,
        default_reply: Reply | None = None,
        refresh_settings: Callable[[], Settings] | None = None,
    ) -> None:
        self._settings = settings
        self._refresh_settings = refresh_settings or (lambda: settings)
        self._channel = channel
        self._models = models
        self._agent = build_agent()
        self._session = session
        self._spending = Spending(session)
        # The agent of the operator: it has the brief, the skills and the steps in the
        # chat. Another session gets its orders from the one that started it.
        self._main = inbox.name == DEFAULT_INBOX
        self._front = front or Front(sys.stdout, terminal=False)
        self._default = default_reply
        # Why the last turn failed, or ``None``.
        self.failure: str | None = None
        # The items whose turn somebody stops, and who does it.
        self.stops: dict[str, str] = {}
        # Tells if the operator stopped the turn of an item. The worker sets it.
        self.halted: Callable[[Item], Awaitable[bool]] | None = None
        self._history = session.history
        self._deliveries = session.deliveries
        self._briefs = Briefs(session.folder)
        self._reads = RoomReads(session.folder)
        # What the next meter tells about an edit of the context.
        self._notes: list[str] = []
        # The runs that ended well. A higher number proves that the model
        # takes calls again.
        self.worked = 0
        # The turns of the chat that ended well. They share one history, so an
        # invocation proves nothing about the call of such a turn.
        self.chats = 0
        # The state for which the operator knows that the budget is too small.
        self._small_budget: CallState | None = None

    async def state(self) -> CallState:
        """What decides now if a model call can work."""
        facts = await asyncio.to_thread(self._channel.facts)
        settings = await asyncio.to_thread(self._refresh_settings)
        return call_state(settings, facts)

    async def _basis(self) -> Basis:
        """Read again for each run: the operator can change it at any time."""
        facts = await asyncio.to_thread(self._channel.facts)
        if not self._main:
            return Basis(facts, "")
        brief = await asyncio.to_thread(metadata.brief, self._settings.metadata, facts)
        return Basis(facts, brief)

    async def _run(
        self,
        basis: Basis,
        turn: Turn,
        step: Step,
        *,
        output: Any = str,
        seen: Sequence[ModelMessage] = (),
    ) -> tuple[Any, list[ModelMessage]]:
        """One run. Raise ``BlockedError`` when no model call works now.
        ``seen`` gets the messages of the run (``capture_run_messages``)."""
        try:
            done = await self._run_with(basis, turn, step, output=output)
        except (NoModelError, ModelHTTPError) as err:
            # After a call that worked, a refused call is the fault of this run:
            # the model takes calls. The run can have paid and used tools, so it
            # must not start again without a limit.
            unused = _unused(turn, seen)
            refused = call_refused(err) and unused
            if isinstance(err, ModelHTTPError) and not (refused or budget_spent(err)):
                raise
            # The state from before the run: a change during the run then
            # counts as a change.
            state = call_state(turn.settings, basis.facts)
            status = err.status_code if isinstance(err, ModelHTTPError) else None
            raise BlockedError(
                cause_of(err),
                state,
                refused=refused,
                budget=budget_spent(err),
                paid=not unused,
                status=status,
                worked=self.worked,
            ) from err
        self.worked += 1
        self._small_budget = None
        return done

    async def _run_with(
        self,
        basis: Basis,
        turn: Turn,
        step: Step,
        *,
        output: Any,
    ) -> tuple[Any, list[ModelMessage]]:
        key, effort = pick(turn.settings, basis.facts, turn.item)
        model = self._models(key)
        skills = (
            await asyncio.to_thread(
                metadata.skills,
                self._settings.metadata,
                self._settings.skills,
                self._settings.state / "skills",
            )
            if self._main
            else ""
        )
        place = self._settings.workspace
        await asyncio.to_thread(forget_jobs, place)
        # One text for the whole run. A change of the file applies from the next
        # turn, so it does not end the prompt cache inside a turn.
        path = self._settings.instructions
        starter = await asyncio.to_thread(starter_instructions, path)
        alone = turn.answer is None
        # The output of an invocation is its result, in each way.
        turn.way = "rule" if alone else way_of(key)
        if turn.answer is not None:
            turn.answer.by_tool = turn.way == "tool"
            turn.answer.early = bool(basis.facts.get("early_replies"))
        how = "" if alone else instructions_of(turn.way)
        extra = ["\n\n".join(t for t in (starter.rstrip(), how, RULE) if t)]
        extra += [f"# Brief of the operator\n\n{basis.brief}"] if basis.brief else []
        extra += [skills] if skills else []

        # Only an answer that must come grows in the chat as a draft.
        answer = turn.answer if turn.reply else None

        async def stream(
            _ctx: RunContext[Turn], events: AsyncIterable[AgentStreamEvent]
        ) -> None:
            if answer is not None:
                await answer.stream(events)

        window = context_window(basis.facts, key, model.context_window)
        folder = turn.record.folder.name
        # An invocation runs beside the chat, and no session keeps its messages.
        file = (
            None
            if alone
            else ContextFile(self._history, folder, step.text, self._notes)
        )
        used = turn.record.used
        meter = Meter(
            folder.partition("-")[0].lstrip("0"),
            turn.record.started,
            key,
            window,
            used,
            self._channel.budget,
            # After the check of a room, or after an earlier run, it is too old.
            first=None if used.requests else basis.facts.get("budget") or {},
            notes=[] if file is None else self._notes,
            mark=cache_mark(model, turn.settings, alone=alone),
        )
        async with _in_time(turn):
            result = await self._agent.run(
                # Always a list: an OpenAI request writes a list and a plain text in
                # two forms, and a provider reads its prompt cache only for the same
                # form.
                None if step.goes_on else [step.text],
                output_type=output,
                message_history=portable(step.history, model),
                model=self._metered(basis, turn, key, model, meter, alone=alone),
                model_settings=run_settings(
                    key,
                    model,
                    effort,
                    turn.settings,
                    alone=alone,
                    capped=has_cap(basis.facts, key),
                ),
                deps=turn,
                instructions=extra,
                capabilities=[
                    # The first one: it sees each result as the model gets it.
                    Recorder[Turn](turn.record, self._session.folder),
                    *([] if file is None else [file]),
                    # With no file, the variable of a parent must not stay.
                    workspace(place, {FILE_VAR: ""} if file is None else file.env),
                ],
                # A history from another folder (for example after a move) must
                # not stop the turn, so the run never continues the workspace of
                # the history.
                workspace="new",
                # The meter counts the requests, because a turn can have more runs.
                usage_limits=UsageLimits(request_limit=None),
                event_stream_handler=None if answer is None else stream,
            )
        return result.output, result.all_messages()

    def _metered(  # noqa: PLR0913 - the parts of the model
        self,
        basis: Basis,
        turn: Turn,
        key: str,
        model: Model,
        meter: Meter | None = None,
        *,
        alone: bool = False,
    ) -> Model:
        # An invocation has only the short entries of the prompt cache.
        cache = turn.settings.cache
        if alone and cache == "1h":
            cache = "5m"
        price = price_of(basis.facts, key, cache)
        most = turn.settings.max_requests
        return MeteredModel(
            model,
            key,
            price,
            self._spending,
            turn.record.used,
            max_requests=most,
            hour=cache == "1h",
            meter=meter,
        )

    async def chat(self, item: Item, *, reply: bool) -> None:
        """A turn of the chat. With ``reply``, the operator waits: the whole
        text of the model is the answer, and a failure is an answer too.
        Without it, the model sends each message with ``hagent-cli`` and ends
        with nothing, and a failure raises. The answer to a room item goes into
        its room. The new messages of a room (``room_news``) get a turn only when
        the quick check says so. Else nothing of them gets into the history."""
        self.failure = None
        if item.kind != PROMPT and await self._again(item):
            return
        # The turn and its place come first, so an early failure has them too.
        place = place_of(item, self._default)
        if place == "stdout":
            self._need_reader()
        answer = answer_at(place, item, self._channel, self._front, again=False)
        async with self._recorded(item, place, answer, reply=reply) as turn:
            if item.id in self.stops:
                # The client stopped it before its start.
                raise asyncio.CancelledError
            record = turn.record
            turn.steps = self._main
            turn.ends_in(turn.settings.turn_seconds)
            try:
                basis = await self._basis()
                if item.kind in ROOM_KINDS and not await self._wakes(turn, basis):
                    record.empty = True
                    return
                await asyncio.to_thread(turn.look_back)
                await self._chat(turn, answer, basis)
            except Exception as err:
                # An item comes back. Nothing brings a prompt back.
                if item.kind != PROMPT or record.sent is not None:
                    raise
                ending = Ending(True, failure=_failure(err), reason=cause_of(err))
                await self._finish(answer, turn, ending)

    async def _wakes(self, turn: Turn, basis: Basis) -> bool:
        """Look at the room. False when it needs no turn."""
        item = turn.item
        if await self._acted_before(item):
            return False
        view = turn.view = await self._view(item, basis)
        wakes = item.kind == "room" or await self._must_read(turn, basis)
        if view is not None:
            await asyncio.to_thread(self._reads.show, item.id, view.mark)
        return wakes

    def waits(self, item: Item) -> bool:
        """True when somebody waits for the answer to ``item``."""
        return person_waits(item) or default_applies(item, self._default)

    def unfinished(self, err: BaseException, item: Item) -> None:
        """Tell that a turn has no result, or that its result is not at its place. The
        record of the result stays, and the next start sends it."""
        self.failure = self.failure or cause_of(err)
        log.error("no result of %s: %s", item.id, log_cause(err))

    @asynccontextmanager
    async def _recorded(
        self,
        item: Item,
        place: str | None,
        answer: Answer | None = None,
        *,
        reply: bool = False,
    ) -> AsyncIterator[Turn]:
        """A turn with its folder, from its start to its end. Each good end of the block
        has a record of the result (``delivery``). An end that sent nothing gets it
        here."""
        settings = await asyncio.to_thread(self._refresh_settings)
        # A parked item can have the data of a merged one.
        data = {**item.raw, "attempt": item.attempt, "data": item.data}
        folder = await asyncio.to_thread(self._session.begin, data)
        record = Record(folder, self._front, destination=place)
        path = str(folder.path / "input.json") if folder.path else None
        record.add("turn_started", item=item.id, kind=item.kind, input=path)
        turn = Turn(self._channel, item, record, settings, answer, reply=reply)
        try:
            yield turn
            if record.sent is None:
                nobody = answer or NoAnswer(self._channel, item.id)
                await self._finish(nobody, turn, Ending(speaks=False))
        except BaseException as err:
            who = self.stops.get(item.id)
            if who and isinstance(err, asyncio.CancelledError):
                await self.stopped(item, who, turn)
            if not record.ended and record.sent and record.sent.state == DELIVERED:
                # The stop came too late.
                record.ends(record.sent)
            if not record.ended:
                reason = f"the {who} stopped the turn" if who else "the agent stopped"
                stopped = isinstance(err, asyncio.CancelledError)
                record.failed(reason if stopped else cause_of(err), delivered=False)
            raise
        finally:
            self.failure = record.reason
            if record.empty:
                await last_write(folder.delete)
            else:
                state = TURN_FAILED if record.reason else FINISHED
                await last_write(self._session.end, folder, state, record.context)

    async def _chat(self, turn: Turn, answer: Answer, basis: Basis) -> None:
        """The part of ``chat`` that calls the model."""
        reply, view = turn.reply, turn.view
        room = turn.item.kind in ROOM_KINDS
        history = await asyncio.to_thread(self._history.load)
        turn.past = history = closed(history)
        question = await self._question(turn.item)
        item = await bring_files(turn.item, self._channel, turn.record.folder)
        before = self._briefs.last
        text = prompt(
            item,
            question=question,
            before=before,
            brief=basis.brief,
            view=view,
            place=answer.place if default_applies(item, self._default) else None,
        )
        turn.text = text
        if reply and item.kind != PROMPT:
            answer.restore(await asyncio.to_thread(self._deliveries.begun, item.id))
            save = partial(self._deliveries.save_begun, item.id)
            answer.keep = lambda replies: asyncio.to_thread(save, replies)
        if self._main and (item.kind == "wake" or before is None):
            # Another turn can use a new brief before its wake, but it does not
            # check the change. So the wake must still show it.
            await asyncio.to_thread(self._briefs.show, item.id, basis.brief)
        run = await self._tries(basis, turn, text, history)
        if run.error is not None:
            await self._failed(answer, turn, run, text, history)
            return
        self.chats += 1
        if reply and run.said and (answer.by_tool or answer.replied):
            await answer.end_with(run.said)
        speaks = True
        if not reply:
            answer.take(run.said or "")
            speaks = run.said is not None
        elif room and not (answer.replied or (answer.text and not answer.by_tool)):
            # A reaction can be the whole answer, and a room needs no filler.
            speaks = False
        ending = Ending(speaks, messages=run.messages, lost=run.lost)
        if cut_off(run.messages):
            # A second try costs again and can end in the same way.
            failure = _failure(CutError(CUT))
            messages = after_failure(run.messages, failure)
            ending = Ending(speaks, failure, CUT, messages, run.lost)
        await self._finish(answer, turn, ending)

    async def _tries(
        self, basis: Basis, turn: Turn, text: str, history: list[ModelMessage]
    ) -> ChatRun:
        """Run a turn. When the provider does not take its context, go on with the next
        step of ``Rescue``."""
        output = REPLY_OUTPUT if turn.reply else QUIET_OUTPUT
        rescue = turn.rescue = Rescue(
            turn.item,
            turn.record.folder,
            self._history,
            text,
            turn.record.kept,
            # A likely cause too, and a choice for one message never costs history.
            careful=chosen(turn.item),
        )
        step = Step(history, text)
        while True:
            turn.lost = step.lost
            # One capture holds the messages of one run only.
            with capture_run_messages() as seen:
                turn.seen = seen
                try:
                    said, messages = await self._run(
                        basis, turn, step, output=output, seen=seen
                    )
                except Exception as err:
                    more = await last_write(
                        partial(
                            rescue.next,
                            err,
                            seen=seen,
                            taken=turn.taken,
                            past=step.history,
                            text=step.text,
                        )
                    )
                    if more is None:
                        return ChatRun(None, seen, turn.lost, err)
                    step = more
                    turn.drop_text()
                    about = {**rescue.about(step), "reason": cause_of(err)}
                    log.warning("a rescue of the context: %s", about["step"])
                    turn.record.add("rescue", **about)
                else:
                    return ChatRun(said, messages, turn.lost)

    async def _failed(
        self,
        answer: Answer,
        turn: Turn,
        run: ChatRun,
        text: str,
        history: list[ModelMessage],
    ) -> None:
        """End a turn that failed. ``text`` is its prompt, and ``history`` is
        the saved history. Raise the error when the item must come again.

        The new history never has the content that the provider refused: each
        later turn would send it again."""
        err = run.error
        assert err is not None  # noqa: S101 - only such a run comes here
        unused = _unused(turn, run.messages)
        if unused:
            # The agent did not read the room and did nothing there.
            await asyncio.to_thread(self._reads.forget, turn.item.id)
        if not run.messages and isinstance(err, ChannelError):
            # Nothing happened yet, and the item comes back.
            raise err
        rescue = turn.rescue
        assert rescue is not None  # noqa: S101 - each turn of the chat has one
        # No other attempt can work.
        over = rescue.over
        if not turn.reply and isinstance(err, BlockedError) and unused:
            known = rescue.small_budget and self._small_budget == err.state
            if not over or known:
                # The same, and the item waits for its model. The operator reads only
                # once a day that the budget is too small.
                raise err
            self._small_budget = err.state if rescue.small_budget else None
        # Nobody waits for a quiet item, so the text tells which one it is.
        failure = _failure(err, "this" if turn.reply else named(turn.item))
        if over and rescue.reset:
            failure = f"{failure} {ALSO_NEW}"
        refused = over or fault_of(err, run.messages) is not None
        if refused and chosen(turn.item):
            failure = f"{failure} {HISTORY_STAYS if unused else WORK_STAYS}"
        kept, lost, ending = run.messages, run.lost, failure
        if unused:
            # No call worked: the saved history stays.
            if refused and not (rescue.small_budget and len(text) <= SHORT_PROMPT):
                text = NO_PROMPT.format(kind=turn.item.kind, id=turn.item.id)
            kept, lost = [*history, _asked(text)], ""
        elif refused or rescue.open:
            # The provider took this input.
            kept = list(turn.taken) or [*history, _asked(text)]
            lost = "" if rescue.open else lost
            ending = f"{failure} {NO_OUTPUTS}"
        messages = after_failure(kept, ending)
        if (not turn.reply and not over) or isinstance(err, ChannelError):
            # The item comes again, and the next attempt knows what this one did.
            await self._save(turn.record, messages, lost)
            raise err
        log.warning("the turn of %s failed: %s", turn.item.id, log_cause(err))
        if not turn.reply:
            # Nobody waits, but the item does not come back, so the operator must know.
            answer = turn.answer = self._at("operator", turn.item)
        done = Ending(True, failure, cause_of(err), messages, lost)
        await self._finish(answer, turn, done)

    async def settle(self, item: Item, *, ended: bool) -> None:
        """Call it when ``item`` ended: its turn checked the brief, and its
        answer cannot post again. ``ended``: the end is on the disk. Else the record of
        the result must stay, because only it stops a second answer."""
        if ended:
            await asyncio.to_thread(self._deliveries.remove, item.id)
        await asyncio.to_thread(self._briefs.settle, item.id)
        await asyncio.to_thread(self._reads.settle, item.id)

    async def _again(self, item: Item) -> bool:
        """End the work of an earlier attempt. True when its answer is at its place
        now."""
        found = await asyncio.to_thread(self._deliveries.get, item.id)
        if found is None:
            # An older program can have posted with no record.
            place = place_of(item, self._default)
            return await self._at(place, item).posted()
        self.failure = found.reason
        if found.state != DELIVERED:
            await self._send_again(found, item)
        if found.count and item.count > found.count:
            # The item came back to the inbox, and the app merged new work into it.
            await asyncio.to_thread(self._reads.settle, item.id)
            await asyncio.to_thread(self._deliveries.remove, item.id)
            self.failure = None
            return False
        log.info("the result of %s is at its place", item.id)
        return True

    async def _send_again(self, found: Delivery, item: Item) -> None:
        """Bring the result of an earlier attempt to its place."""
        if found.place is None:
            found.place = place_of(item, self._default)
        await self._learn(found, item.kind)
        answer = self._at(found.place, item)
        try:
            if not await answer.posted():
                await self._deliver(answer, found, item)
            else:
                await self._arrived(found)
        except asyncio.CancelledError:
            if who := self.stops.get(item.id):
                await self.stopped(item, who)
            raise

    async def _learn(self, found: Delivery, kind: str) -> None:
        """Put the turn of ``found`` into the history, when the process died between
        the record and the history."""
        if found.state != MADE:
            return
        if found.session == self._session.name and found.place != CALLER:
            history = await asyncio.to_thread(self._history.load)
            about = _asked(LEARNED.format(kind=kind, id=found.id, turn=found.turn))
            text = found.text or "I sent no text."
            if open_turn(history) == found.turn:
                history = after_cut(history, text)
            else:
                history = after_failure([*history, about], found.whole or text)
            await self._write_history(history, "")
        found.state = READY
        await asyncio.to_thread(self._deliveries.save, found)

    def _at(self, place: str | None, item: Item) -> Answer:
        return answer_at(place, item, self._channel, self._front, again=True)

    async def stopped(self, item: Item, who: str, turn: Turn | None = None) -> None:
        """Somebody stopped the work on ``item``, at any moment before its answer was at
        its place. The history gets a note in place of the answer that nobody got, and
        no retry sends this answer. ``turn`` is the one that runs; without it, only an
        earlier attempt can have an answer."""
        if turn is None:
            sent = await asyncio.to_thread(self._deliveries.get, item.id)
        else:
            sent = turn.record.sent
        if sent is not None and sent.state == DELIVERED:
            await self._arrived(sent)
            return
        answer = turn.answer if turn is not None else None
        if sent is not None:
            place = sent.place or place_of(item, self._default)
            way = answer or self._at(place, item)
            if await way.arrived(sent):
                # The stop came while the answer was on its way, or the process died
                # before it knew that the answer arrived.
                await self._arrived(sent)
                return
        kept = await self._until_stop(turn, sent)
        if kept is not None:
            text = f"The {who} stopped this turn. No answer was sent."
            if answer is not None and answer.begun:
                text += " The chat shows the start of it."
            if turn is not None and turn.record.folder.path is not None:
                text += f" Its steps are in {turn.record.folder.path}/turn.jsonl."
            problem = await self._write_history(after_stop(kept, text), "")
            if turn is not None and not problem:
                turn.record.context = self._history.path
        if item.kind == PROMPT:
            if sent is not None:
                await asyncio.to_thread(self._deliveries.remove, sent.id)
            return
        gone = Delivery(item.id, NOWHERE, "", item=item.id, state=DELIVERED)
        gone.session = self._session.name
        gone.turn = turn.record.folder.name if turn is not None else ""
        await asyncio.to_thread(self._deliveries.save, gone)

    async def _until_stop(
        self, turn: Turn | None, sent: Delivery | None
    ) -> Sequence[ModelMessage] | None:
        """The messages of the session up to the end of a stopped turn. ``None``: the
        history knows nothing of it."""
        if turn is not None:
            if turn.item.kind == "invocation" or not turn.text:
                return None
            if turn.kept is not None:
                return turn.kept
            if turn.rescue is not None and turn.rescue.open:
                # No provider took the context of the run that stopped.
                return turn.taken or [*turn.past, _asked(turn.text)]
            return turn.seen if turn.called else [*turn.past, _asked(turn.text)]
        if sent is None or sent.session != self._session.name or sent.place == CALLER:
            return None
        history = await asyncio.to_thread(self._history.load)
        said = history[-1].text if history and _is_response(history[-1]) else None
        # Another turn can have come after the one that made the answer.
        return history if said and said.strip() in sent.text else None

    async def send_waiting(self) -> None:
        """Send the results of the prompts of an earlier process. The program that
        started it is gone, so its stdout is no place any more."""
        found = await asyncio.to_thread(
            lambda: list(self._deliveries.of_prompts(self._session.name))
        )
        for result in found:
            await self._learn(result, PROMPT)
            if result.state == READY and result.place not in {None, "stdout"}:
                item = Item.prompt("", self._channel)
                try:
                    await self._at(result.place, item).finish(result)
                except ChannelError as err:
                    log.warning("a result waits for the next start: %s", log_cause(err))
                    return
            await asyncio.to_thread(self._deliveries.remove, result.id)

    async def _finish(self, answer: Answer, turn: Turn, ending: Ending) -> None:
        """The one end of a turn. First comes the record, so no retry does the work
        again. Then come the history and the answer, when there is one."""
        item, record = turn.item, turn.record
        prompt_id = f"{self._session.name}:{record.folder.name}"
        speaks = ending.speaks
        answer.settle()
        result = record.sent = Delivery(
            prompt_id if item.kind == PROMPT else item.id,
            (answer.place if speaks else None) or NOWHERE,
            answer.whole(ending.failure) if speaks else "",
            item="" if item.kind == PROMPT else item.id,
            session=self._session.name,
            turn=record.folder.name,
            state=MADE if ending.messages is not None else READY,
            reason=ending.reason,
            usage=record.used.data(),
            count=item.count,
            said=answer.said,
            before=answer.before,
            text_key=answer.key,
            files=answer.files,
            reply=None if ending.failure or not speaks else answer.sent,
        )
        await self._keep(result)
        if ending.messages is not None:
            turn.kept = ending.messages
            note = await self._save(record, ending.messages, ending.lost)
            # These two lines are for the operator. After a turn of a room, the next
            # answer in the chat tells about a lost history.
            room = item.kind in ROOM_KINDS
            lost = "" if room else self._history.lost
            speaks = speaks or bool(lost)
            if speaks:
                result.place = answer.place or NOWHERE
                note = "" if room else note
                result.text = answer.whole(ending.failure, note, lost)
                if note or lost:
                    result.reply = None
            result.state = READY
        if result.place == NOWHERE:
            await self._arrived(result)
            if speaks:
                record.ends(result)
            else:
                record.finished("", answer.place if turn.reply else None)
            return
        await self._keep(result)
        await self._deliver(answer, result, item, turn)

    async def _keep(self, result: Delivery) -> None:
        """Write the record. Nothing brings a prompt back, so without a place it needs
        none."""
        if result.item or result.place != NOWHERE:
            await asyncio.to_thread(self._deliveries.save, result)

    async def _deliver(
        self,
        answer: Answer,
        result: Delivery,
        item: Item,
        turn: Turn | None = None,
    ) -> None:
        """Bring ``result`` to its place. ``turn`` made it, when it still runs. The
        app refuses the answer to a stopped message or invocation. It cannot do so for
        another place, so the last look at the item is here."""
        if item.kind != PROMPT and self.halted is not None and await self.halted(item):
            raise asyncio.CancelledError
        if str(result.place).startswith("inbox:") and len(result.text) > MAX_ITEM_TEXT:
            result.file = await asyncio.to_thread(
                self._deliveries.keep_text, result.id, result.text
            )
        limit = float(self._settings.turn_seconds)
        seconds = limit if turn is None else turn.record.patience
        try:
            await answer.finish(result)
            if result.place == "stdout":
                await self._front.drain(seconds)
                self._need_reader()
        except ChannelError as err:
            stopped = err.code == "stopped"
            if err.code == "expired" and self.halted is not None:
                # For an invocation. Its deadline can be over too.
                stopped = await self.halted(item)
            if not stopped:
                raise
            # The stop of the operator came first.
            self.stops[item.id] = "operator"
            raise asyncio.CancelledError from err
        if result.place != "stdout":
            # A stop comes too late from here on.
            result.state = DELIVERED
        # With JSON lines, this event is the result on stdout. So the turn ends only
        # when the reader has it.
        if turn is not None:
            turn.record.close_calls(result.reason)
        event = end_event(result)
        self._front.event(event)
        if result.place == "stdout":
            await self._front.drain(seconds)
            self._need_reader()
        if turn is not None:
            turn.record.ends(result, event)
        await self._arrived(result)

    def _need_reader(self) -> None:
        if self._front.gone:
            msg = "nobody reads stdout"
            raise BrokenPipeError(msg)

    async def _arrived(self, result: Delivery) -> None:
        """Note that the place has the result, or that there is none. Nothing brings a
        prompt back, so its record goes. The one of an item stays until ``settle``."""
        await asyncio.to_thread(self._history.told, result.text)
        if not result.item:
            await asyncio.to_thread(self._deliveries.remove, result.id)
            return
        result.state = DELIVERED
        await asyncio.to_thread(self._deliveries.save, result)

    async def _save(
        self, record: Record, messages: list[ModelMessage], lost: str
    ) -> str:
        """Save the history after a turn. Return a line for the operator when it is not
        on the disk."""
        cause = await self._write_history(messages, lost)
        if not cause:
            record.context = self._history.path
        return cause

    async def _write_history(self, messages: list[ModelMessage], lost: str) -> str:
        """A failure, for example a full disk, never stops the turn: its work is
        done."""
        try:
            await last_write(self._history.save, messages, lost)
        except OSError as err:
            log.warning("cannot save the chat history: %s", log_cause(err))
            cause = err.strerror or str(err) or type(err).__name__
            return (
                f"I could not save the chat history: {cause}."
                " My next turn does not know this one."
            )
        return ""

    async def _question(self, item: Item) -> Mapping[str, Any] | None:
        """The message that an ``answer`` item answers."""
        ident = item.data.get("message_id")
        if item.kind != "answer" or not ident:
            return None
        try:
            found = await asyncio.to_thread(self._channel.message, str(ident))
        except ChannelUnavailableError:
            raise
        except ChannelError as err:
            log.warning("no question %s: %s", ident, log_cause(err))
            return None
        return found.raw

    async def _acted_before(self, item: Item) -> bool:
        """True when an earlier attempt of ``item`` did its work in the room: a post
        through the shell must not come a second time. The rest of the news is still
        new then. A person who gets only a reaction can still wait for a text."""
        mark = self._reads.shown(item.id) if item.attempt > 1 else None
        if mark is None:
            return False
        reactions = not item.from_person
        try:
            acted = await asyncio.to_thread(
                mark.acted, self._channel, reactions=reactions
            )
        except ChannelUnavailableError:
            raise
        except ChannelError as err:
            log.warning("no messages of the room %s: %s", mark.room, log_cause(err))
            return False
        if acted and item.kind == "room_news":
            # The item can name messages that came after the first attempt.
            await asyncio.to_thread(self._reads.settle, item.id)
            return False
        return acted

    async def _view(self, item: Item, basis: Basis) -> RoomView | None:
        """The room of ``item``. The turn also runs without it."""
        # The messages before the news, and before the first mention, are old.
        start = item.data.get("from") or item.data.get("message_id") or 1
        news = item.kind == "room_news"
        held = await self._held(item.room)
        read = self._reads.read(item.room)
        if read is None or news:
            read = max(read or 0, int(start) - 1)
        if held is not None:
            read = min(read, held)
        if news:
            # Before the check: the agent can also stop there.
            await asyncio.to_thread(self._reads.hold, item.room, read)
        own = str(basis.facts.get("agent_id") or "")
        view = await look(self._channel, item, own, read)
        if view is None:
            await asyncio.to_thread(self._reads.free, item.room)
        return view

    async def _held(self, room: str) -> int | None:
        """Where the messages of an open news item start: its turn died, and it did
        not come back yet. When that turn already acted in the room, its messages are
        not new: a second answer would come."""
        held = self._reads.held(room)
        if held is None:
            return None
        for mark in self._reads.shown_in(room):
            try:
                acted = await asyncio.to_thread(mark.acted, self._channel)
            except ChannelUnavailableError:
                raise
            except ChannelError as err:
                log.warning("no messages of the room %s: %s", room, log_cause(err))
                continue
            if acted:
                await asyncio.to_thread(self._reads.free, room, mark.last)
                held = None
        return held

    async def _must_read(self, turn: Turn, basis: Basis) -> bool:
        """True when the chat model must read the news of a room."""
        view = turn.view
        if view is None or not view.news:
            return False
        try:
            async with _in_time(turn):
                return await must_read(
                    turn.settings,
                    self._models,
                    metered=partial(self._metered, basis, turn),
                    facts=basis.facts,
                    brief=basis.brief,
                    view=view,
                    item_data=turn.item.data,
                )
        except BlockedError as err:
            err.worked = self.worked
            raise

    async def invocation(self, item: Item) -> None:
        """Post the result of an invocation. It runs beside the chat and does
        not see the chat history. The result ends the item."""
        seconds = _seconds_left(item.deadline)
        if seconds <= 0:
            return
        try:
            if await self._again(item):
                return
        except ChannelError as err:
            if err.code != "bad_request":
                raise
            # The process died before it could repair this result.
            await asyncio.to_thread(self._deliveries.remove, item.id)
        async with self._recorded(item, CALLER) as turn:
            await self._invocation(turn)

    async def _invocation(self, turn: Turn) -> None:
        item, record = turn.item, turn.record
        answer = CallerAnswer(self._channel, item)
        output, as_json = _output(item.data)
        plain = item.data.get("result_schema") is None
        text = prompt(await bring_files(item, self._channel, record.folder))
        if as_json:
            schema = json.dumps(item.data["result_schema"], ensure_ascii=False)
            text += f"\n\nAnswer only with a JSON value for this JSON schema:\n{schema}"
        own = turn.settings.invocation_seconds or math.inf
        turn.ends_in(min(_seconds_left(item.deadline), own))
        history: list[ModelMessage] = []
        for left in reversed(range(RESULT_TRIES)):
            value, history = await self._run(
                await self._basis(),
                turn,
                Step(history, text),
                output=output,
            )
            if cut_off(history):
                if not plain:
                    # A part of a JSON value can be a wrong one.
                    raise CutError(CUT)
                answer.take(f"{value}\n\n[{CUT.capitalize()}.]")
                await self._finish(answer, turn, Ending(speaks=True, reason=CUT))
                return
            try:
                result = _json(value) if as_json else value
                answer.take(value if plain else json.dumps(result, ensure_ascii=False))
                await self._finish(answer, turn, Ending(speaks=True))
            except (ValueError, ChannelError) as err:
                if isinstance(err, ChannelError) and err.code != "bad_request":
                    raise
                # Another result comes, or none.
                await asyncio.to_thread(self._deliveries.remove, item.id)
                record.sent = None
                if not left:
                    raise
                text = f"The caller refused the result: {err}. Send a correct one."
            else:
                return


def _failure(err: BaseException, what: str = "this") -> str:
    if above_budget(err.__cause__ or err):
        return SMALL_BUDGET.format(what=what)
    return f"I could not finish {what}. Cause: {_told_cause(err)}."


def _is_response(message: ModelMessage) -> TypeIs[ModelResponse]:
    return isinstance(message, ModelResponse)


def _asked(text: str) -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(text)])


def _unused(turn: Turn, seen: Sequence[ModelMessage]) -> bool:
    """True when the run ended before the first output of the model."""
    if turn.called:
        return False
    # An error inside an open stream leaves the broken response. It is empty
    # when the provider refused the call there.
    return (
        not seen
        or not seen[-1].parts
        or (isinstance(seen[-1], ModelResponse) and filtered(seen[-1]))
        or any(isinstance(p, UserPromptPart) for p in seen[-1].parts)
    )


def _seconds_left(deadline: str | None) -> float:
    if deadline is None:
        return 600.0
    return (datetime.fromisoformat(deadline) - datetime.now(UTC)).total_seconds()
