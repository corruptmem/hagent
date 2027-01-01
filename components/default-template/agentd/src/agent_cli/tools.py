"""The tools of the default agent, and the steps that the chat shows.

The agent has a shell, a tool to look at an image or a PDF and one to show a file in
its answer (``files``), and one tool that ends a turn with no text. For all
things of hagent (messages, questions, requests, Home Assistant) it runs
``hagent-cli`` in the shell.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shlex
import shutil
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter
from pydantic_ai import (
    ModelRetry,
    RunContext,
    SkipToolExecution,
    TextOutput,
    ToolOutput,
)
from pydantic_ai.capabilities import (
    AbstractCapability,
    LocalWorkspace,
    WrapToolExecuteHandler,
)
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.workspaces import WorkspaceError
from pydantic_ai_harness import Shell
from pydantic_ai_harness._workspace import metadata_dir
from pydantic_ai_harness.shell._jobs import Job
from pydantic_ai_harness.shell._toolset import _job_id

from agent_cli.answer import Answer
from agent_cli.channel import ROOM_KINDS, Channel, ChannelError, Item
from agent_cli.journal import log_cause
from agent_cli.prompts import room_late, room_post, room_react
from agent_cli.record import Record
from agent_cli.rescue import Rescue, filtered
from agent_cli.rooms import TALK_MESSAGES, RoomView, is_agent
from agent_cli.settings import Settings
from agent_cli.trace import traceparent
from agent_cli.waits import one_cancel
from agent_cli.ways import REPLY, Way

log = logging.getLogger(__name__)

# The time for the look into the room before a post.
LATE_SECONDS = 5.0


@dataclass(slots=True)
class Turn:
    """The dependencies of a run: the channel and the inbox item. ``answer``
    is the text for the operator in a turn of the chat. ``reply`` is true when
    the operator waits for it. ``called`` is true after the first model call
    that worked. ``view`` is the room of a room item. ``reminded`` is true after the
    one reminder for a turn that wants to end with nothing. ``held`` is true after
    the one post that waited for newer messages. ``steps`` is true when the chat shows
    the steps. ``past`` is the history before the turn, ``text`` the prompt, ``seen``
    the messages of the run so far, ``taken`` the last input that the provider
    accepted, and ``kept`` the history of a turn that ended.
    ``lost`` is the text for the operator about a new context, while no file tells it
    yet. ``rescue`` is the help for a context that the provider does not take.
    ``deadline`` is the end of the turn (``time.monotonic``), with all its checks and
    repairs. ``way`` is how the model tells its answer from a remark. ``closing`` is the
    ID of the call of ``reply`` that ends the turn."""

    channel: Channel
    item: Item
    record: Record
    settings: Settings
    answer: Answer | None = None
    reply: bool = False
    called: bool = False
    view: RoomView | None = None
    reminded: bool = False
    held: bool = False
    steps: bool = True
    seen: Sequence[ModelMessage] = ()
    taken: Sequence[ModelMessage] = ()
    past: Sequence[ModelMessage] = ()
    lost: str = ""
    rescue: Rescue | None = None
    text: str = ""
    kept: Sequence[ModelMessage] | None = None
    deadline: float | None = None
    way: Way = "rule"
    closing: str | None = None
    # The IDs of the messages that the commands of this attempt posted.
    receipts: set[str] = field(default_factory=set)
    # The IDs of the texts that the chat had at the start of a repeated attempt.
    # None: nobody knows them.
    old: frozenset[str] | None = None

    def ends_in(self, seconds: float) -> None:
        """Set the time limit. The reader of stdout has the same one."""
        self.deadline = self.record.deadline = time.monotonic() + seconds

    async def late(self, command: str) -> str | None:
        """The notice for a ``command`` that posts in the room of this turn, when
        others wrote there after the model read it. The command must not run then.

        It holds back one post of a turn at most, so it cannot loop. When the app
        does not answer soon, the post goes out."""
        view = self.view
        if view is None or self.held:
            return None
        if not re.search(rf"\broom\s+post\s+['\"]?{re.escape(view.room)}\b", command):
            return None
        try:
            async with asyncio.timeout(LATE_SECONDS):
                page = await asyncio.to_thread(
                    self.channel.room_messages,
                    view.room,
                    after=view.last,
                    limit=TALK_MESSAGES,
                )
        except (ChannelError, TimeoutError) as err:
            log.info("cannot look for newer messages before a post: %s", log_cause(err))
            return None
        newer = [
            m
            for m in page.get("messages") or ()
            if view.is_new(m) and not m.get("withheld")
        ]
        # Another command of the same answer can be faster.
        if not newer or self.held:
            return None
        self.held = True
        return room_late(view, newer)

    def drop_text(self) -> None:
        """A model call failed, and another one follows (``Answer.drop``)."""
        if self.reply and self.answer is not None:
            self.answer.drop()

    def acted(self) -> bool:
        """True when the agent posted or reacted in the room in this turn. When the
        app does not tell it, the turn must not go on for that."""
        if self.view is None:
            return False
        try:
            return self.view.mark.acted(self.channel)
        except ChannelError as err:
            log.info("cannot read what this turn did in the room: %s", log_cause(err))
            return True

    def posted(self) -> bool:
        """True when a command of this attempt already posted a message: in the room of
        the turn, else in the chat. The app knows it: each command has the trace of its
        item, so ``started_by`` of a message in the chat names the item.

        The app does not know the attempt. It also does not know which session wrote a
        message of a room. There, a message counts only with a receipt, and only when
        it is newer than the start of the attempt: a command can also print an old ID.
        In all other cases, the turn asks."""
        item = self.item
        try:
            if item.kind in ROOM_KINDS:
                view = self.view
                return view is not None and any(
                    is_agent(m.get("sender"), view.own)
                    and str(m["id"]) in self.receipts
                    for m in self.channel.room_after(view.room, view.last)
                )
            return any(
                m.raw.get("started_by") == item.id
                and m.state == "final"
                and (
                    item.attempt == 1
                    or (self.old is not None and m.id in self.receipts - self.old)
                )
                for m in self.channel.texts_after(item.id)
            )
        except ChannelError as err:
            # A message too many is better than a lost one.
            log.info("cannot read what this turn posted: %s", log_cause(err))
            return False

    def look_back(self) -> None:
        """Learn which texts an earlier attempt of the item left in the chat."""
        if self.item.attempt == 1 or self.item.kind in ROOM_KINDS:
            return
        try:
            self.old = frozenset(m.id for m in self.channel.texts_after(self.item.id))
        except ChannelError as err:
            log.info("cannot read what the chat had before: %s", log_cause(err))

    @property
    def quiet(self) -> bool:
        """True in a turn of the chat that nobody waits for."""
        return self.answer is not None and not self.reply


SHELL_TEXT = """Run a shell command in this machine as root and return its output.

`foreground` (the default) waits up to `timeout` seconds (default 120, at most
270). It returns stdout and stderr together, then the PID, the path of the log,
the path of the status file and the exit code. A command that still runs at the
timeout is not stopped. `background` returns the PID and the paths at once. Read
the log later with `tail`, and stop the command with the `kill` command that the
result names. Nothing tells you when it ends.

The output is cut to its last 16 KB. The log has all of it. Read a long file or
log in parts of 15000 bytes: `head -c 15000 FILE`, then `tail -c +15001 FILE |
head -c 15000`, and so on."""


STALLED = """The computer stalled for some seconds, so this call failed. The command
got a stop. It can be done in part, in full or not at all. Look at that before you run
it again."""


class PlainShell(Shell[Turn]):
    """The shell of the Pydantic AI harness with a text of its own: the one of the
    harness names a tool ``read_file``. It also has no line about the working
    directory. That comes after the brief, and ``instructions.md`` has it."""

    async def prepare_tools(
        self, ctx: RunContext[Turn], tool_defs: list[ToolDefinition]
    ) -> list[ToolDefinition]:
        del ctx
        return [
            replace(d, description=SHELL_TEXT) if d.name == "shell" else d
            for d in tool_defs
        ]

    async def for_run(self, ctx: RunContext[Turn]) -> AbstractCapability[Turn]:
        del ctx
        return self

    async def wrap_tool_execute(
        self,
        ctx: RunContext[Turn],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        """End the command of a call that fails or that a cancel ends: the model
        never gets its PID. The harness does this only for a command whose start it
        saw to the end.

        The harness gives the start of a process 5 s. A computer with a busy disk can
        need longer, and that must not end the turn. The harness deletes the files of
        some of these commands. So nobody knows if the command ran, and only the
        model can decide to run it again."""
        del tool_def
        if call.tool_name != "shell":
            return await handler(args)
        try:
            result = await one_cancel(handler(args))
        except TimeoutError as err:
            # The end of the time of the turn is a cancel here, and no TimeoutError.
            log.warning("the computer stalled at a command: %s", log_cause(err))
            await one_cancel(_stop_lost(ctx), pass_on=False)
            return STALLED
        except BaseException:
            await one_cancel(_stop_lost(ctx), pass_on=False)
            raise
        ctx.deps.receipts |= posted_ids(str(args.get("command") or ""), str(result))
        return result


def posted_ids(command: str, output: str) -> set[str]:
    """The IDs that hagent-cli printed for its posts: a line ``id: …``, or the JSON of
    the message. It prints nothing for a post that failed."""
    if not re.search(r"\b(?:message|room)\s+post\s", command):
        return set()
    found = set(re.findall(r"(?m)^id: (\S+)$", output))
    for line in output.splitlines():
        if line.startswith("{"):
            with contextlib.suppress(ValueError):
                found.add(str(json.loads(line).get("id")))
    return found


# The machine belongs to the agent, so no command is blocked and nothing is
# hidden in the output.
SHELL = PlainShell(
    id="shell",
    tools=["shell"],
    denied_commands=[],
    allow_interactive=True,
    default_timeout=120,
)
# The harness keeps a folder with the log of each command, and never deletes one.
JOBS = Path(".pydantic-ai-harness/shell")
JOB_DAYS = 1


async def _stop_lost(ctx: RunContext[Turn]) -> None:
    """End the command of the call ``ctx``, when it still runs.

    The command waits until its starter saw ``status.json``. The starter is dead
    now. So a command without this file never runs, and the file has the PID of each
    other one."""
    job_id = _job_id(ctx)
    if job_id is None:
        return
    place = ctx.workspace
    try:
        # The harness uses a temporary folder when it cannot write the normal one.
        base = await metadata_dir(place, JOBS.name, temp_fallback=True)
        folder = place.paths.join(base, job_id)
        status = json.loads(
            await place.read_bytes(place.paths.join(folder, "status.json"))
        )
        pid = int(status["pid"])
        if status["exit_code"] is not None or not _leads(pid, job_id):
            return
        job = Job(workspace=place, directory=folder, pid=pid, pgid=pid, combined=True)
        await job.kill()
        await job.cleanup()
    except FileNotFoundError:
        return
    except (OSError, WorkspaceError, ValueError, KeyError, TypeError) as err:
        log.warning(
            "cannot stop the command of the call %s: %s", job_id, log_cause(err)
        )


def _leads(pid: int, job_id: str) -> bool:
    """True when ``pid`` is the supervisor of the job and leads a group and a session
    of its own. Another process can have the number of an ended one."""
    proc = Path(f"/proc/{pid}")
    try:
        # The name before the last ")" can hold each character.
        _state, _parent, group, session, *_ = (
            (proc / "stat").read_text().rpartition(")")[2].split()
        )
        # The folder of the job is an argument of its supervisor.
        ours = job_id.encode() in (proc / "cmdline").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return ours and int(group) == int(session) == pid


def workspace(folder: Path, env: Mapping[str, str]) -> LocalWorkspace[Turn]:
    """The place where the commands run, with the whole environment of the
    agent and ``env``."""
    return LocalWorkspace(folder, env={**os.environ, **env}, authority="none")


def forget_jobs(folder: Path) -> None:
    """Delete the logs of the commands that ended more than a day ago. A command
    that runs keeps its log."""
    old = time.time() - JOB_DAYS * 86400
    for status in (folder / JOBS).glob("*/status.json"):
        try:
            job = json.loads(status.read_bytes())
            runs = job["exit_code"] is None and Path(f"/proc/{job['pid']}").exists()
            if not runs and status.stat().st_mtime < old:
                shutil.rmtree(status.parent)
        except (OSError, ValueError, KeyError, TypeError) as err:
            log.warning(
                "the log folder %s stays: %s", status.parent.name, log_cause(err)
            )


def end_silently(ctx: RunContext[Turn]) -> None:
    """End the turn with no more text. Use it when the operator needs to know
    nothing new: nothing changed for them, or you sent it already with
    `hagent-cli message post`. In a room, use it after a post or a reaction, or
    when you have nothing to add. When nobody waits for an answer, the chat shows
    nothing, also not a text that you write beside this call. When somebody waits
    for an answer, give the answer first.
    """
    turn = ctx.deps
    # A text that is there is the answer. A refusal makes the model write it
    # a second time.
    answer = turn.answer if turn.reply else None
    # With ``reply``, a plain text is a remark. It is the answer only when the model
    # gives no other one.
    plain = turn.way != "tool" or (turn.reminded and turn.item.kind != "room")
    if answer and (answer.replied or (plain and answer.text)):
        return
    if turn.item.kind == "room":
        # A mention asks for a response. One reminder is enough: the agent can
        # still have a reason to stay quiet.
        if turn.reminded or turn.acted():
            return
        turn.reminded = True
        raise ModelRetry(_reminder(turn))
    if turn.reply:
        # The chat shows the earlier texts as remarks. One reminder is enough: the
        # item then gets the short standard answer.
        if turn.reminded and turn.answer and turn.answer.begun:
            return
        turn.reminded = True
        how = (
            "Send it with `reply`" if turn.way == "tool" else "End the turn with a text"
        )
        msg = f"The operator waits for an answer. {how}."
        raise ModelRetry(msg)


def _reminder(turn: Turn) -> str:
    answer = (
        ("answer with `reply`" if turn.way == "tool" else "answer with a text")
        if turn.reply
        else f"answer with `{room_post(turn.item, turn.view)}` in the shell"
    )
    return (
        "You were mentioned, and the room shows no reply and no reaction from you."
        f" Now {answer}, or react with `{room_react(turn.item)}`. When there is a good"
        " reason to stay quiet, call `end_silently` again."
    )


async def _plain_text(ctx: RunContext[Turn], text: str) -> str | None:
    """A plain text in a turn that nobody waits for. A model writes one by
    habit, so the model must first choose an end. The text of the last try
    goes to the chat, or to the room of a mention: a lost message is worse than
    one too many. After news of a room, it goes nowhere: a remark that nobody asked
    for is worse there. After a message of the turn itself, the text is only a closing
    word, and it goes nowhere too."""
    item = ctx.deps.item
    nowhere = ctx.deps.answer is not None and ctx.deps.answer.place is None
    if nowhere and (not ctx.deps.steps or ctx.retry >= ctx.max_retries):
        # The answer of another session. An answer to it could go on for ever.
        log.info("%s: the text of the model goes nowhere", item.id)
        return None
    if await asyncio.to_thread(ctx.deps.posted):
        log.info("%s: the turn posted already, so its last text goes nowhere", item.id)
        return None
    if item.kind == "room_news":
        if ctx.deps.reminded:
            log.info("%s: a plain text goes nowhere", item.id)
            return None
        ctx.deps.reminded = True
        msg = (
            "This text did not get into the room. When it adds something new that the"
            f" others need, send it now with `{room_post(item)}` in the shell. Then,"
            " or when it does not, call `end_silently`."
        )
        raise ModelRetry(msg)
    if ctx.retry < ctx.max_retries and item.kind == "room":
        msg = (
            "This text did not get into the room. When the sender needs it to go on,"
            f" send it now with `{room_post(item, ctx.deps.view)}` in the shell. Then,"
            " or when nobody needs it, call `end_silently`."
        )
        raise ModelRetry(msg)
    if ctx.retry < ctx.max_retries:
        msg = (
            "This text did not reach the operator. When it tells them something"
            " new, for example a result, a problem or a change that you made,"
            " send it now with `hagent-cli message post` in the shell. Then, or when"
            " there is nothing new for them, call `end_silently`."
        )
        raise ModelRetry(msg)
    log.warning("%s: the model chose no end, so its text posts", ctx.deps.item.id)
    return text.strip()


# How a turn of the chat ends. The two kinds have the same output tool, so a
# request has the same tools in both.
SILENT_END = ToolOutput(end_silently, name="end_silently")
# The operator waits: the text of the model is the answer.
REPLY_OUTPUT = [SILENT_END, str]
# Nobody waits. ``TextOutput`` keeps the tool choice of the provider free: not
# each model permits a forced one, and a model that must call a tool can call the
# same one again and again.
QUIET_OUTPUT = [SILENT_END, TextOutput[str | None](_plain_text)]


def step_text(tool: str, args: Mapping[str, Any]) -> str | None:
    """The step of a tool call, or ``None`` for a tool with no step."""
    if tool == "shell":
        # The instructions ask for a comment in the first line.
        lines = str(args.get("command") or "").strip().splitlines()
        return (lines[0].lstrip("#!").strip() if lines else "") or "Run a command"
    if tool == "attach_file":
        return f"Look at {Path(str(args.get('path') or 'a file')).name}"
    if tool == "show_file":
        return f"Show {Path(str(args.get('path') or 'a file')).name}"
    return None


@dataclass
class EmptyEnd(AbstractCapability[Turn]):
    """Make an empty response a silent end in a chat turn that nobody waits
    for, and in a turn of a room. Without it, the run asks for a text again, fails
    and comes back. Pydantic AI can take ``None`` as an output, but then the model
    gets a second tool for the same end."""

    async def after_model_request(
        self,
        ctx: RunContext[Turn],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        del request_context
        if not filtered(response):
            ctx.deps.called = True
        if (
            not (ctx.deps.quiet or ctx.deps.item.kind == "room")
            # A cut or refused response is a failure, not an end.
            or response.finish_reason in {"length", "content_filter", "error"}
            or response.state != "complete"
            or not all(
                isinstance(p, ThinkingPart)
                or (isinstance(p, TextPart) and not p.content.strip())
                for p in response.parts
            )
        ):
            return response
        call = ToolCallPart("end_silently", {})
        return replace(response, parts=[*response.parts, call])


_BOOL = TypeAdapter(bool)


def _ends_turn(call: ToolCallPart) -> bool:
    try:
        args = call.args_as_dict(raise_if_invalid=True)
        # As Pydantic AI reads it: a model can write "true".
        return _BOOL.validate_python(args.get("end_turn"))
    except (ValueError, AssertionError, TypeError):
        # The model gets the error and calls again.
        return False


def _close(turn: Turn, response: ModelResponse, ends: set[str]) -> ModelResponse:
    """End the turn after the calls of ``reply`` in ``response``, with no more call of
    the model, when one of them asks for it. The silent end comes last, so it sees them.
    Beside another tool, the turn goes on: the model must see its result."""
    calls = [p for p in response.parts if isinstance(p, ToolCallPart)]
    replies = [p for p in calls if p.tool_name == REPLY]
    silent = [p for p in calls if p.tool_name in ends]
    rest = [p for p in response.parts if p not in silent]
    turn.closing = None
    if len(replies) + len(silent) < len(calls):
        return replace(response, parts=rest)
    if not silent and not any(map(_ends_turn, replies)):
        return response
    turn.closing = replies[-1].tool_call_id
    end = silent[0] if silent else ToolCallPart("end_silently", {})
    return replace(response, parts=[*rest, end])


@dataclass
class Steps(AbstractCapability[Turn]):
    """Hold back a post when the room has newer messages (``Turn.late``). Post the text
    before a tool call as a message of its own (``Answer.split``). Post a step
    before each other tool call, and give a command the trace of its call. The hooks run
    inside the span of the tool call, so the step links to this span."""

    async def after_model_request(
        self,
        ctx: RunContext[Turn],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        turn = ctx.deps
        ends = {t.name for t in request_context.model_request_parameters.output_tools}
        calls = {p.tool_name for p in response.parts if isinstance(p, ToolCallPart)}
        if not turn.reply or turn.answer is None:
            return response
        # A text beside the call that ends the turn is the answer, when the turn has no
        # other one. With ``reply``, it is a remark.
        remark = turn.way == "tool" or turn.answer.replied
        if turn.steps and calls and (remark or not calls & ends):
            await turn.answer.split()
        return _close(turn, response, ends) if REPLY in calls else response

    async def before_tool_execute(
        self,
        ctx: RunContext[Turn],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        del tool_def
        if call.tool_name == "shell":
            late = await ctx.deps.late(str(args.get("command") or ""))
            if late is not None:
                raise SkipToolExecution(late)
        text = step_text(call.tool_name, args) if ctx.deps.steps else None
        if text is not None:
            await self._post(ctx, text)
        context = traceparent()
        if call.tool_name == "shell" and context is not None:
            # hagent-cli sends it, so the app counts its calls under this step.
            # The history keeps the command of the model.
            line = f"export TRACEPARENT={shlex.quote(context)}\n"
            return {**args, "command": line + args["command"]}
        return args

    async def _post(self, ctx: RunContext[Turn], text: str) -> None:
        try:
            await asyncio.to_thread(ctx.deps.channel.step, text)
        except ChannelError as err:
            # A step is only information. It never stops the work.
            log.info("the step did not post: %s", log_cause(err))
