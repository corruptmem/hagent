"""One run of the Pydantic AI agent for one inbox item."""

from __future__ import annotations

import asyncio
import json
import logging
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
from typing import Any

from pydantic_ai import Agent, RunContext, StructuredDict, capture_run_messages
from pydantic_ai.exceptions import ModelHTTPError, UserError
from pydantic_ai.messages import (
    AgentStreamEvent,
    ModelMessage,
    ModelRequest,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits
from pydantic_ai_harness.compaction import (
    ClearToolResults,
    SlidingWindowCompaction,
    TieredCompaction,
    pin,
)

from agent_cli import metadata
from agent_cli.answer import Answer, RoomAnswer, must_arrive
from agent_cli.args import Reply
from agent_cli.channel import (
    ROOM_KINDS,
    Channel,
    ChannelError,
    ChannelUnavailableError,
    Item,
)
from agent_cli.check import must_read
from agent_cli.files import attach_file
from agent_cli.history import (
    Briefs,
    RoomReads,
    after_failure,
    smaller,
)
from agent_cli.models import (
    BlockedError,
    CallState,
    NoModelError,
    budget_spent,
    call_refused,
    call_state,
    error_text,
    has_cap,
    model_key,
    reasoning_effort,
    run_settings,
)
from agent_cli.prompts import prompt
from agent_cli.record import Record, Recorder, bring_files
from agent_cli.replies import (
    PROMPT,
    InboxAnswer,
    OperatorAnswer,
    StdoutAnswer,
    default_applies,
    person_waits,
)
from agent_cli.rooms import RoomView, look
from agent_cli.settings import Settings
from agent_cli.spending import MeteredModel, Spending, Used, price_of
from agent_cli.store import (
    DEFAULT_INBOX,
    FINISHED,
    TURN_FAILED,
    InboxFiles,
    Session,
    TurnFolder,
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

log = logging.getLogger(__name__)

MAX_CAUSE = 500
# The tries for a result that the schema of the caller refuses.
RESULT_TRIES = 3
# The statuses that the content of a call can cause: the saved history, the
# prompt or a tool output.
CONTENT_REFUSED = frozenset({400, 413, 422})
# What the history holds in place of the content that the provider refused.
NO_PROMPT = (
    "[The model provider refused the text of this inbox item ({kind} {id}), so"
    " this history does not have it.]"
)
NO_OUTPUTS = (
    "The provider refused a later call of this turn, so this history does not"
    " have my tool calls and their results. I can have used tools before that."
)
# ``metadata.skills`` of a session that gets none.
NO_SKILLS: tuple[list[Any], dict[str, Any], str] = ([], {}, "")
SKILLS_HEAD = "# Skills from other sources"


def starter_instructions(path: Path | None) -> str:
    """The starter instructions: the file in the machine, else the
    packaged text. No text without a path."""
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return resources.files("agent_cli").joinpath("instructions.md").read_text()


def cause_of(err: BaseException) -> str:
    """The cause of a failed run, for the operator."""
    if isinstance(err, TimeoutError):
        return "the turn took too long"
    if isinstance(err, ModelHTTPError):
        text = error_text(err) or err
        return f"the model call failed ({err.status_code}): {text}"[:MAX_CAUSE]
    return f"{err or type(err).__name__}"[:MAX_CAUSE]


def build_agent(settings: Settings) -> Agent[Turn, str]:
    target = settings.history_tokens
    return Agent(
        name="agentd",
        deps_type=Turn,
        tools=[attach_file],
        retries=2,
        capabilities=[
            # No tier calls a model, so a long chat never costs more and a
            # spent budget never stops the compaction.
            TieredCompaction(
                tiers=[
                    ClearToolResults(keep_pairs=3),
                    SlidingWindowCompaction(
                        keep_tokens=target // 2, preserve_first_user_message=False
                    ),
                ],
                target_tokens=target,
            ),
            SHELL,
            Steps(),
            EmptyEnd(),
        ],
    )


@dataclass(frozen=True, slots=True)
class Basis:
    """What a run starts from: ``GET /self`` and the brief."""

    facts: Mapping[str, Any]
    brief: str


@dataclass(frozen=True, slots=True)
class ChatRun:
    """How a turn of the chat ended. ``past`` is the history that the run got.
    ``lost`` is the text for the operator when it is smaller than the saved
    one."""

    said: Any
    messages: list[ModelMessage]
    past: list[ModelMessage]
    lost: str = ""
    error: Exception | None = None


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
            log.info("the result schema goes into the prompt: %s", err)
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
    ) -> None:
        self._settings = settings
        self._channel = channel
        self._models = models
        self._agent = build_agent(settings)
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
        self.on_gone: Callable[[], None] = lambda: None
        # Tells if the operator stopped the turn of an item. The worker sets it.
        self.halted: Callable[[Item], Awaitable[bool]] | None = None
        self._history = session.history
        self._ready = inbox.ready
        self._briefs = Briefs(session.folder)
        self._reads = RoomReads(session.folder)
        # The runs that ended well. A higher number proves that the model
        # takes calls again.
        self.worked = 0
        # The turns of the chat that ended well. They share one history, so an
        # invocation proves nothing about the call of such a turn.
        self.chats = 0

    async def state(self) -> CallState:
        """What decides now if a model call can work."""
        facts = await asyncio.to_thread(self._channel.facts)
        return call_state(self._settings, facts)

    async def _basis(self) -> Basis:
        """Read again for each run: the operator can change it at any time."""
        facts = await asyncio.to_thread(self._channel.facts)
        if not self._main:
            return Basis(facts, "")
        brief = await asyncio.to_thread(metadata.brief, self._settings.metadata, facts)
        return Basis(facts, brief)

    async def _run(  # noqa: PLR0913 - the parts of one run
        self,
        basis: Basis,
        turn: Turn,
        text: str,
        history: list[ModelMessage],
        *,
        output: Any = str,
        seconds: float | None = None,
        seen: Sequence[ModelMessage] = (),
    ) -> tuple[Any, list[ModelMessage]]:
        """One run. Raise ``BlockedError`` when no model call works now.
        ``seen`` gets the messages of the run (``capture_run_messages``)."""
        try:
            done = await self._run_with(
                basis, turn, text, history, output=output, seconds=seconds
            )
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
            state = call_state(self._settings, basis.facts)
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
        return done

    async def _run_with(  # noqa: PLR0913 - the parts of one run
        self,
        basis: Basis,
        turn: Turn,
        text: str,
        history: list[ModelMessage],
        *,
        output: Any,
        seconds: float | None,
    ) -> tuple[Any, list[ModelMessage]]:
        key = model_key(self._settings, basis.facts)
        model = self._models(key)
        effort = reasoning_effort(self._settings, basis.facts)
        skills, levels, note = (
            await asyncio.to_thread(metadata.skills, self._settings.metadata)
            if self._main
            else NO_SKILLS
        )
        place = self._settings.workspace
        await asyncio.to_thread(forget_jobs, place)
        # One text for the whole run. A change of the file applies from the next
        # turn, so it does not end the prompt cache inside a turn.
        path = self._settings.instructions
        starter = await asyncio.to_thread(starter_instructions, path)
        extra = [starter] if starter else []
        extra += [f"# Brief of the operator\n\n{basis.brief}"] if basis.brief else []
        extra += [f"{SKILLS_HEAD}\n\n{note}"] if note else []

        # Only an answer that must come grows in the chat as a draft.
        answer = turn.answer if turn.reply else None

        async def stream(
            _ctx: RunContext[Turn], events: AsyncIterable[AgentStreamEvent]
        ) -> None:
            if answer is not None:
                await answer.stream(events)

        async with asyncio.timeout(seconds or self._settings.turn_seconds):
            result = await self._agent.run(
                # The compaction keeps a pinned part. Without the pin, a turn
                # with much tool output drops its own prompt.
                pin(text).content,
                output_type=output,
                message_history=history,
                model=self._metered(basis, key, model, turn.record.used),
                model_settings=run_settings(
                    key,
                    model,
                    effort,
                    self._settings,
                    alone=turn.answer is None,
                    capped=has_cap(basis.facts, key),
                ),
                deps=turn,
                instructions=extra,
                capabilities=[
                    # The first one: it sees each result as the model gets it.
                    Recorder[Turn](turn.record, self._session.folder),
                    workspace(place, levels),
                    *skills,
                ],
                # A history from another folder (for example after a move) must
                # not stop the turn, so the run never continues the workspace of
                # the history.
                workspace="new",
                usage_limits=UsageLimits(request_limit=self._settings.max_requests),
                event_stream_handler=None if answer is None else stream,
            )
        return result.output, result.all_messages()

    def _metered(
        self, basis: Basis, key: str, model: Model, used: Used | None = None
    ) -> Model:
        price = price_of(basis.facts, key, self._settings.cache)
        return MeteredModel(model, key, price, self._spending, used)

    async def chat(self, item: Item, *, reply: bool) -> None:
        """A turn of the chat. With ``reply``, the operator waits: the whole
        text of the model is the answer, and a failure is an answer too.
        Without it, the model sends each message with ``hagent-cli`` and ends
        with nothing, and a failure raises. The answer to a room item goes into
        its room. The new messages of a room (``room_news``) get a turn only when
        the quick check says so. Else nothing of them gets into the history."""
        self.failure = None
        room = item.kind in ROOM_KINDS
        if item.kind != PROMPT and await self._answered(item):
            return
        basis = await self._basis()
        view = None
        if room:
            if await self._acted_before(item):
                return
            view = await self._view(item, basis)
            wakes = item.kind == "room" or await self._must_read(item, basis, view)
            if view is not None:
                await asyncio.to_thread(self._reads.show, item.id, view.mark)
            if not wakes:
                return
        async with self._recorded(item) as record:
            answer = self._answer(item, record.folder)
            turn = Turn(self._channel, item, record, answer, reply=reply, view=view)
            turn.steps = self._main
            await self._chat(turn, answer, basis)

    def waits(self, item: Item) -> bool:
        """True when somebody waits for the answer to ``item``."""
        return person_waits(item) or default_applies(item, self._default)

    def _answer(self, item: Item, folder: TurnFolder) -> Answer:
        """The place of the answer to ``item``."""
        default = self._default
        if item.kind in ROOM_KINDS:
            return RoomAnswer(self._channel, item)
        if default is not None and default_applies(item, default):
            if default.kind == "stdout":
                return StdoutAnswer(self._front, self._channel, item)
            if default.kind == "inbox":
                return InboxAnswer(
                    self._channel, item, default.inbox, self._session.name, folder
                )
            if item.kind == PROMPT:
                return OperatorAnswer(self._channel, item.id)
        return Answer(self._channel, item.id, again=item.attempt > 1)

    def unfinished(self, err: BaseException) -> None:
        """Tell that a prompt got no turn, or no answer. No item brings it back."""
        if self.failure is None:
            self.failure = cause_of(err)
            event = {"type": "turn_failed", "turn": None, "reason": self.failure}
            self._front.event({**event, "destination": None})
        log.error("the prompt failed: %s", self.failure)

    @asynccontextmanager
    async def _recorded(self, item: Item) -> AsyncIterator[Record]:
        """The folder of a turn, from its start to its end."""
        data = {
            k: getattr(item, k)
            for k in ("id", "kind", "cause", "cause_text", "created_at", "attempt")
        }
        folder = await asyncio.to_thread(
            self._session.begin, {**data, "data": item.data}
        )
        record = Record(folder, self._front.event)
        path = str(folder.path / "input.json") if folder.path else None
        record.add("turn_started", item=item.id, kind=item.kind, input=path)
        try:
            yield record
        except BaseException as err:
            if not record.ended:
                who = self.stops.get(item.id)
                reason = f"the {who} stopped the turn" if who else "the agent stopped"
                stopped = isinstance(err, asyncio.CancelledError)
                record.failed(reason if stopped else cause_of(err))
            raise
        finally:
            self.failure = record.reason
            state = TURN_FAILED if record.reason else FINISHED
            await asyncio.to_thread(self._session.end, folder, state, record.context)

    async def _chat(self, turn: Turn, answer: Answer, basis: Basis) -> None:
        """The part of ``chat`` that needs the folder of the turn."""
        reply, view, record = turn.reply, turn.view, turn.record
        room = turn.item.kind in ROOM_KINDS
        history = await asyncio.to_thread(self._history.load)
        question = await self._question(turn.item)
        item = await bring_files(turn.item, self._channel, record.folder)
        before = self._briefs.last
        text = prompt(
            item,
            question=question,
            before=before,
            brief=basis.brief,
            view=view,
            place=answer.place if default_applies(item, self._default) else None,
        )
        if self._main and (item.kind == "wake" or before is None):
            # Another turn can use a new brief before its wake, but it does not
            # check the change. So the wake must still show it.
            await asyncio.to_thread(self._briefs.show, item.id, basis.brief)
        try:
            run = await self._tries(basis, turn, text, history)
        except asyncio.CancelledError:
            if who := self.stops.get(item.id):
                # The next turn must know what this one did.
                kept = turn.seen if turn.called else [*history, _asked(text)]
                ending = f"The {who} stopped this turn."
                if record.folder.path is not None:
                    ending += f" Its steps are in {record.folder.path}/turn.jsonl."
                await self._save(record, after_failure(list(kept), ending), "")
            raise
        if run.error is not None:
            await self._failed(answer, turn, run, text, history)
            return
        self.chats += 1
        said = run.said
        note = await self._save(record, run.messages, run.lost)
        # These two lines are for the operator. After a turn of a room, the next
        # answer in the chat tells about a lost history.
        lost = "" if room else self._history.lost
        note = "" if room else note
        if not reply:
            if said is None and not lost:
                record.finished("", None)
                return
            answer.take(said or "")
        elif room and not answer.text:
            # A reaction can be the whole answer, and a room needs no filler.
            record.finished("", answer.place)
            return
        await self._finish(answer, turn, answer.whole(note, lost))

    async def _tries(
        self, basis: Basis, turn: Turn, text: str, history: list[ModelMessage]
    ) -> ChatRun:
        """Run a turn. When the provider refuses its first call, the saved
        history can be the cause, and then each later turn would fail too. So
        try the histories of ``smaller``, at most three. No tool ran before such
        a try."""
        output = REPLY_OUTPUT if turn.reply else QUIET_OUTPUT
        more = smaller(history)
        past, lost = history, ""
        while True:
            # One capture holds the messages of one run only.
            with capture_run_messages() as seen:
                turn.seen = seen
                try:
                    said, messages = await self._run(
                        basis, turn, text, past, output=output, seen=seen
                    )
                except Exception as err:
                    # ``BlockedError`` with such a status: no call of the run
                    # worked.
                    blocked = isinstance(err, BlockedError)
                    if not (more and blocked and _content_refused(err)):
                        return ChatRun(None, seen, past, lost, err)
                    log.warning("try a smaller chat history: %s", err)
                else:
                    return ChatRun(said, messages, past, lost)
            past, lost = more.pop(0)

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
        if not turn.reply and isinstance(err, BlockedError) and unused:
            # The same, and the item waits for its model.
            raise err
        failure = f"I could not finish this. Cause: {cause_of(err)}."
        refused = _content_refused(err)
        kept, lost, ending = run.messages, run.lost, failure
        if unused:
            # No call worked: the saved history stays.
            if refused:
                text = NO_PROMPT.format(kind=turn.item.kind, id=turn.item.id)
            kept, lost = [*history, _asked(text)], ""
        elif refused:
            kept = [*run.past, _asked(text)]
            ending = f"{failure} {NO_OUTPUTS}"
        note = await self._save(turn.record, after_failure(kept, ending), lost)
        if not turn.reply or isinstance(err, ChannelError):
            raise err
        log.warning("the turn of %s failed: %r", turn.item.id, err)
        extra = () if turn.item.kind == "room" else (note, self._history.lost)
        answer.failed = True
        await self._finish(
            answer, turn, answer.whole(failure, *extra), reason=cause_of(err)
        )

    async def settle(self, item: Item) -> None:
        """Call it when ``item`` ended: its turn checked the brief, and its
        answer cannot post again."""
        await asyncio.to_thread(self._ready.remove, item.id)
        await asyncio.to_thread(self._briefs.settle, item.id)
        await asyncio.to_thread(self._reads.settle, item.id)

    async def _answered(self, item: Item) -> bool:
        """End the work of an earlier attempt. True when its answer is at its place
        now."""
        answer = self._answer(item, TurnFolder(None))
        if not await answer.posted():
            ready = self._ready.get(item.id)
            if ready is None:
                return False
            await self._post(answer, ready)
            event = {"type": "turn_finished", "turn": None, "item": item.id}
            self._front.event({**event, "answer": ready, "destination": answer.place})
            self._arrived(answer)
        await self._sent(item)
        return True

    async def _finish(
        self, answer: Answer, turn: Turn, text: str, *, reason: str | None = None
    ) -> None:
        """Send the answer and end the turn. Keep the answer until its place has it.
        With a ``reason``, the turn failed."""
        item = turn.item
        if item.kind != PROMPT:
            if self.halted is not None and await self.halted(item):
                raise asyncio.CancelledError
            await asyncio.to_thread(self._ready.add, item.id, text)
        await self._post(answer, text)
        if reason is None:
            turn.record.finished(text, answer.place)
        else:
            turn.record.failed(reason, answer.place, text)
        self._arrived(answer)
        if item.kind != PROMPT:
            await self._sent(item)

    def _arrived(self, answer: Answer) -> None:
        try:
            answer.arrived()
        except OSError:
            self.on_gone()
            raise

    async def _sent(self, item: Item) -> None:
        """Forget the ready answer of the chat. The one of a room stays until
        ``settle``: after a crash, only its text shows that it is in the room."""
        if item.kind != "room":
            await asyncio.to_thread(self._ready.remove, item.id)

    async def _post(self, answer: Answer, text: str) -> None:
        await answer.finish(text)
        lost = self._history.lost
        if lost and lost in text:
            self._history.told()

    async def _save(
        self, record: Record, messages: list[ModelMessage], lost: str
    ) -> str:
        """Save the history. A failure, for example a full disk, never stops
        the turn: its work is done. Return a line for the operator."""
        try:
            await asyncio.to_thread(self._history.save, messages, lost)
        except OSError as err:
            log.warning("cannot save the chat history: %s", err)
            cause = err.strerror or str(err) or type(err).__name__
            return (
                f"I could not save the chat history: {cause}."
                " My next turn does not know this one."
            )
        record.context = self._history.path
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
            log.warning("no question %s: %s", ident, err)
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
            log.warning("no messages of the room %s: %s", mark.room, err)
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
                log.warning("no messages of the room %s: %s", room, err)
                continue
            if acted:
                await asyncio.to_thread(self._reads.free, room, mark.last)
                held = None
        return held

    async def _must_read(self, item: Item, basis: Basis, view: RoomView | None) -> bool:
        """True when the chat model must read the news of a room."""
        if view is None or not view.news:
            return False
        try:
            return await must_read(
                self._settings,
                self._models,
                metered=partial(self._metered, basis),
                facts=basis.facts,
                brief=basis.brief,
                view=view,
                item_data=item.data,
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
        async with self._recorded(item) as record:
            await self._invocation(item, record)

    async def _invocation(self, item: Item, record: Record) -> None:
        output, as_json = _output(item.data)
        text = prompt(await bring_files(item, self._channel, record.folder))
        if as_json:
            schema = json.dumps(item.data["result_schema"], ensure_ascii=False)
            text += f"\n\nAnswer only with a JSON value for this JSON schema:\n{schema}"
        turn = Turn(self._channel, item, record)
        history: list[ModelMessage] = []
        for left in reversed(range(RESULT_TRIES)):
            value, history = await self._run(
                await self._basis(),
                turn,
                text,
                history,
                output=output,
                seconds=_seconds_left(item.deadline),
            )
            try:
                result = _json(value) if as_json else value
                await must_arrive(lambda r=result: item.result(r))  # type: ignore[misc]
            except (ValueError, ChannelError) as err:
                if isinstance(err, ChannelError) and err.code != "bad_request":
                    raise
                if not left:
                    raise
                text = f"The caller refused the result: {err}. Send a correct one."
            else:
                whole = result if isinstance(result, str) else json.dumps(result)
                record.finished(whole, "caller")
                return


def _content_refused(err: Exception) -> bool:
    """True when the content of the call can be the cause of ``err``."""
    if isinstance(err, BlockedError):
        return err.status in CONTENT_REFUSED
    return isinstance(err, ModelHTTPError) and err.status_code in CONTENT_REFUSED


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
        or any(isinstance(p, UserPromptPart) for p in seen[-1].parts)
    )


def _seconds_left(deadline: str | None) -> float:
    if deadline is None:
        return 600.0
    return (datetime.fromisoformat(deadline) - datetime.now(UTC)).total_seconds()
