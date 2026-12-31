"""The context of the agent as a file that it can edit in a turn.

After each model call, the agent gets the messages of the call as ``context.edit.json``
(``workfile``). It is a JSON list with one message on each line. Before the next call,
``ContextFile`` takes the file. When the agent changed it, the call uses the changed
messages and the ones that came after them.

``context.json`` stays the history of the program. A change gets into it, and into the
messages of the run, only after the provider took a call with it. Until then, only that
one call has the change. So each other end of the call (a refusal, an error, a stop or a
crash) needs no way back: the old messages are still there. The first call of a turn is
the same: the provider can refuse the saved history.

The program checks a changed file before it uses it. A bad one changes nothing. It stays
as ``context.refused.json``, and the meter of the next call tells the reason.

``agent-cli context`` lists the parts of the file and does the same check.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ModelHTTPError, RetryModelRequest
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelResponse,
    ThinkingPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.usage import RequestUsage
from pydantic_ai_harness.compaction import (
    ClearToolResults,
    SlidingWindowCompaction,
    TieredCompaction,
)

from agent_cli.edit import (
    BadContextError,
    check,
    fingerprint,
    prompt_text,
    size_of,
)
from agent_cli.history import (
    CONTEXT,
    History,
    line_of,
    not_open,
    read_json,
    saved_form,
    without_reasoning,
    write_file,
)
from agent_cli.journal import log_cause
from agent_cli.settings import Settings
from agent_cli.store import Store, StoreError, checked_name
from agent_cli.tools import Turn
from agent_cli.waits import last_write
from agent_cli.workfile import (
    WorkFile,
    need_version,
    stamped,
    unstamped,
    version_of,
)

log = logging.getLogger(__name__)

# The statuses that the content of a call can cause: the saved history, the
# prompt or a tool output.
CONTENT_REFUSED = frozenset({400, 413, 422})
# The most tokens that the history of a call has with no setting. A model with a small
# window gets half of it, so that the instructions, the tools and the answer have room.
# A larger window does not raise it: an agent pays for its whole history in each call.
# After an hour with no call, Anthropic writes the history to its cache again, for
# 2 times the input price. At 3 USD for a million tokens, this is 0.36 USD for 60,000
# tokens and 1.20 USD for 200,000. The default budget of a day is 0.50 USD.
MOST_TOKENS = 60_000
# The variables of the shell of the agent, for ``agent-cli context``.
FILE_VAR = "AGENTD_CONTEXT"
PROMPT_VAR = "AGENTD_CONTEXT_PROMPT"
LIMIT_VAR = "AGENTD_CONTEXT_LIMIT"
START = 60
# Notes for the meter.
USED = "context edit: used"
NOT_USED = "context edit: refused, nothing changed. Cause: "
STOPPED = (
    "context edit: the program stopped while it used your file. Look at your messages"
)
# These ones stay until the agent got them, also after a restart.
KEPT = (NOT_USED, STOPPED)
NO_FILE = "context edit: not possible now, the program cannot write the file"


def target_tokens(settings: Settings, window: int | None) -> int:
    """The size of the history that the automatic compaction holds."""
    if settings.history_tokens is not None:
        return settings.history_tokens
    return min(MOST_TOKENS, window // 2) if window else MOST_TOKENS


def compaction(target: int) -> TieredCompaction[Any]:
    """The last guard of the size. No tier calls a model, so a long chat never costs
    more and a spent budget never stops the compaction."""
    return TieredCompaction(
        tiers=[
            ClearToolResults(keep_pairs=3),
            SlidingWindowCompaction(
                keep_tokens=target // 2, preserve_first_user_message=False
            ),
        ],
        target_tokens=target,
    )


# ------------------------------------------------------------------------ edit


def _live(new: ModelMessage, old: Sequence[tuple[Any, Any]]) -> ModelMessage:
    """A changed message with the live parts of the run where they did not change: the
    file has no image and no pin. ``old`` has pairs of a part in the file and the live
    one. A prompt can have the same text in another form, and it needs its pin too."""
    parts = [
        next((live for shown, live in old if shown == p or _same_prompt(shown, p)), p)
        for p in new.parts
    ]
    changed: Any = new
    message = not_open(replace(changed, parts=parts))
    if isinstance(message, ModelResponse) and not any(
        isinstance(p, ThinkingPart) for p in message.parts
    ):
        # OpenAI refuses the ID of a part without the reasoning before it.
        (message,) = without_reasoning([message])
    return message


def _same_prompt(one: Any, other: Any) -> bool:
    return (
        isinstance(one, UserPromptPart)
        and isinstance(other, UserPromptPart)
        and prompt_text(one) == prompt_text(other)
    )


def edited(
    messages: Sequence[ModelMessage],
    shown: Sequence[bytes],
    live: Sequence[ModelMessage],
) -> list[ModelMessage]:
    """The checked ``messages`` of a changed file, for the run. ``shown`` has the lines
    that the file had for the messages ``live``."""
    same = dict(zip(shown, live, strict=True))
    old: list[tuple[Any, Any]] = []
    for line, message in same.items():
        (before,) = ModelMessagesTypeAdapter.validate_json(b"[%s]" % line)
        old += zip(before.parts, message.parts, strict=True)
    return [same.get(line_of(m)) or _live(m, old) for m in messages]


def _unmeasured(message: ModelMessage) -> ModelMessage:
    """``message`` with no usage. The compaction would take the old size of the context
    from it."""
    if isinstance(message, ModelResponse) and message.usage.input_tokens:
        return replace(message, usage=RequestUsage())
    return message


@dataclass
class ContextFile(AbstractCapability[Turn]):
    """Gives the agent the context of one run as a file, takes its changes, and holds
    the history below ``target``. ``prompt`` is the text of the turn with the folder
    name ``turn``. ``notes`` are the lines for the next meter.

    Each look at the files runs to its end, also when a stop comes (``last_write``).
    Else a late write could replace what the end of the turn saves."""

    history: History
    turn: str
    prompt: str
    target: int
    notes: list[str]
    # The provider took a call of this run.
    _begun: bool = field(default=False, init=False)
    # ``context.json`` has all that the provider took.
    _saved: bool = field(default=False, init=False)
    # The agent has a file. The lines of its messages, and how many of them each older
    # copy has. A copy counts while the messages at its start did not change.
    _given: bool = field(default=False, init=False)
    _lines: list[bytes] = field(default_factory=list, init=False)
    _copies: dict[str, int] = field(default_factory=dict, init=False)
    # The messages with an edit, for the call that runs, and the ones without it. When
    # the provider refuses the edit, only the second ones are there.
    _edit: list[ModelMessage] | None = field(default=None, init=False)
    _plain: list[ModelMessage] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self._file = WorkFile(self.history.path.parent)

    @property
    def limit(self) -> int:
        """The most tokens of an edited file. The compaction would cut a larger one."""
        return 2 * self.target

    @property
    def env(self) -> dict[str, str]:
        """For ``agent-cli context`` in the shell of the agent."""
        return {
            FILE_VAR: str(self._file.path),
            PROMPT_VAR: fingerprint(self.prompt),
            LIMIT_VAR: str(self.limit),
        }

    async def before_model_request(
        self, ctx: RunContext[Turn], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        self._edit = self._plain = None
        if self._begun:
            await last_write(self._save, list(ctx.messages), ctx.deps)
            self._edit = await last_write(self._look, list(ctx.messages))
        else:
            await last_write(self._clean)
        guard: TieredCompaction[Turn] = compaction(self.target)
        request_context = await guard.before_model_request(ctx, request_context)
        if self._edit is None:
            return request_context
        self._plain = list(request_context.messages)
        # The guard changes the messages of its context, so the edit has its own.
        trial = replace(ctx, messages=self._edit)
        request_context = replace(request_context, messages=list(self._edit))
        return await guard.before_model_request(trial, request_context)

    async def after_model_request(
        self,
        ctx: RunContext[Turn],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        """The provider took the messages, and no tool of the response runs yet."""
        del request_context
        edit, self._edit = self._edit, None
        if edit is not None:
            # The response can be there already.
            ends = isinstance(ctx.messages[-1], ModelResponse)
            ctx.messages[:] = [*edit, *(ctx.messages[-1:] if ends else [])]
        sent = list(ctx.messages)
        if isinstance(sent[-1], ModelResponse):
            sent.pop()
        ctx.deps.taken = sent
        # The meter of this call had the notes.
        await last_write(self._keep_notes)
        if not self._begun or edit is not None:
            self._begun = True
            await last_write(self._save, sent, ctx.deps)
        if any(isinstance(p, ToolCallPart) for p in response.parts):
            await last_write(self._give, sent)
        return response

    async def prepare_model_request(
        self, ctx: RunContext[Turn], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        del ctx
        if self._plain is None or self._edit is not None:
            return request_context
        return replace(request_context, messages=list(self._plain))

    async def on_model_request_error(
        self,
        ctx: RunContext[Turn],
        *,
        request_context: ModelRequestContext,
        error: Exception,
    ) -> ModelResponse:
        """The call with an edit failed, so the edit goes. When the provider refused the
        content, ask again with the old messages."""
        del ctx, request_context
        if self._edit is None:
            raise error
        self._edit = None
        status = error.status_code if isinstance(error, ModelHTTPError) else None
        if status not in CONTENT_REFUSED:
            await last_write(self._refuse, "the model call with it failed")
            raise error
        await last_write(self._refuse, "the provider refused it")
        raise RetryModelRequest from error

    def _clean(self) -> None:
        """A turn can end before a call uses the change, for example in a crash. No
        later turn uses it: nothing tells how old it is."""
        self._not_used()
        try:
            found = read_json(self._file.notice)
            for note in found if isinstance(found, list) else ():
                if str(note).startswith(KEPT) and note not in self.notes:
                    self.notes.append(note)
        except OSError as err:
            log.warning("cannot read a note about the context: %s", log_cause(err))
        try:
            if self._file.stopped():
                # The history can have the change: the program saves it first.
                self._put_away(STOPPED)
            if self._file.unread():
                self._refuse("the turn ended before a call could use it")
        except OSError as err:
            log.warning("cannot clean up the old context: %s", log_cause(err))

    def _look(self, messages: list[ModelMessage]) -> list[ModelMessage] | None:
        """Take the file of the agent. Return ``messages`` with its change, or ``None``
        with no good change."""
        if not self._given:
            return None
        self._given = False
        try:
            data = self._file.take()
        except OSError as err:
            log.warning("cannot take the context of the agent: %s", log_cause(err))
            self._tell(f"{NOT_USED}the program cannot read the file ({err.strerror})")
            return None
        if data is None:
            self._tell(f"{NOT_USED}the file is not there")
            return None
        try:
            found = self._merged(data, messages)
        except BadContextError as err:
            self._refuse(str(err))
            return None
        if found is None:
            self._file.drop()
        return found

    def _merged(
        self, data: bytes, messages: Sequence[ModelMessage]
    ) -> list[ModelMessage] | None:
        """``messages`` with the change of ``data``, or ``None`` with no change."""
        changed, version = unstamped(data)
        if version == version_of([line_of(m) for m in changed]):
            return None
        check(changed, prompt=fingerprint(self.prompt), limit=self.limit)
        need_version(version)
        count = self._copies.get(version)
        if count is None:
            msg = (
                "the file comes from an old copy, and the context changed since then."
                f" Start again from {self._file.path}"
            )
            raise BadContextError(msg)
        found = edited(changed, self._lines[:count], messages[:count])
        was, now = size_of(messages[:count]), size_of(found)
        self.notes.append(f"{USED}. About {was} tokens became {now}")
        return [_unmeasured(m) for m in (*found, *messages[count:])]

    def _refuse(self, why: str) -> None:
        """Keep the file that the program took, and tell the agent."""
        self._not_used()
        self._put_away(f"{NOT_USED}{why}")

    def _put_away(self, note: str) -> None:
        """The note comes first: after a crash in between, the file is still a taken
        one, and the next start tells it again."""
        self._tell(f"{note}. Your file is {self._file.refused}")
        try:
            self._file.refuse()
        except OSError as err:
            log.warning("cannot keep the refused context: %s", log_cause(err))
            self.notes.pop()
            self._tell(note)

    def _tell(self, note: str) -> None:
        log.warning("refused a changed context")
        self.notes.append(note)
        self._keep_notes()

    def _keep_notes(self) -> None:
        """Write the notes about a change that no meter with an answer had yet. So they
        also come after a restart."""
        kept = [n for n in self.notes if n.startswith(KEPT)]
        try:
            if kept:
                write_file(self._file.notice, json.dumps(kept).encode())
            else:
                self._file.notice.unlink(missing_ok=True)
        except OSError as err:
            log.warning("cannot keep a note about the context: %s", log_cause(err))

    def _not_used(self) -> None:
        """The call that had this note did not work."""
        self.notes[:] = [n for n in self.notes if not n.startswith(USED)]

    def _save(self, messages: list[ModelMessage], turn: Turn) -> None:
        """Save what the provider took. A full disk never stops the turn."""
        try:
            self.history.show(messages, self.turn, lost=turn.lost, first=not turn.past)
        except OSError as err:
            self._saved = False
            log.warning("cannot write the context: %s", log_cause(err))
            return
        turn.lost = ""
        self._saved = True
        # The history has the last change now, so its copy can go.
        self._file.drop()

    def _give(self, messages: list[ModelMessage]) -> None:
        """Give the agent the messages of the call. While the history is not on the
        disk, there is no new file: its change would take the place of the last one."""
        if not self._saved:
            self.notes.append(NO_FILE)
            return
        plain = saved_form(messages)
        lines = [line_of(m) for m in plain]
        if lines[: len(self._lines)] != self._lines:
            self._copies.clear()
        self._lines = lines
        self._copies[version_of(lines)] = len(lines)
        try:
            data = stamped(plain, lines, fingerprint(self.prompt))
            try:
                self._file.publish(data)
            except FileExistsError:
                # A job in the background wrote a file while the model worked.
                self._file.take()
                self._refuse("the file came while a model call ran")
                self._file.publish(data)
            self._given = True
        except (OSError, BadContextError) as err:
            log.warning("cannot give the context to the agent: %s", log_cause(err))
            self.notes.append(NO_FILE)


# --------------------------------------------------------------------- command


def _kind(part: Any) -> str:
    name = getattr(part, "tool_name", None)
    return f"{part.part_kind} {name}" if name else str(part.part_kind)


def _start(part: Any) -> str:
    if isinstance(part, UserPromptPart):
        text = prompt_text(part)
    elif isinstance(part, ToolCallPart):
        text = part.args_as_json_str()
    elif isinstance(part, ThinkingPart):
        text = part.content or "(encrypted reasoning)"
    else:
        text = str(getattr(part, "content", "") or "")
    short = " ".join(text[: START * 4].split())
    return short if len(short) <= START else short[:START] + "…"


def _size(message: ModelMessage, part: Any) -> int | None:
    """The size of ``part``. Nobody knows the one of encrypted reasoning."""
    if isinstance(part, ThinkingPart) and not part.content:
        return None
    whole: Any = message
    return size_of([replace(whole, parts=[part])])


def listing(messages: Sequence[ModelMessage], prompt: str | None, largest: int) -> str:
    """The parts with their number, size, kind and start."""
    rows = [
        (f"{index}.{number}", _size(message, part), part)
        for index, message in enumerate(messages)
        for number, part in enumerate(message.parts)
    ]
    if largest:
        rows = sorted(rows, key=lambda row: -(row[1] or 0))[:largest]
    lines = [f"{'part':<8} {'tokens':>7}  {'kind':<22} start"]
    for number, size, part in rows:
        shown = "?" if size is None else size
        current = isinstance(part, UserPromptPart) and (
            fingerprint(prompt_text(part)) == prompt
        )
        mark = "[the prompt of this turn] " if current else ""
        lines.append(f"{number:<8} {shown:>7}  {_kind(part):<22} {mark}{_start(part)}")
    return "\n".join(lines)


HELP = """\
List the parts of your context and check the file. The part 12.0 is the first part of
the message 12: `.[12].parts[0]` in jq. The message 12 is on line 14 of the file: the
first line is "[".

To make your context smaller, change the file: replace a long text by a short one, or
remove whole messages. Keep each tool call together with its result, and keep the
message with the prompt of this turn as it is, with its metadata. Your next model call
uses the file. A bad file changes nothing, and the meter tells you why.

Write a draft beside the file, for example "$AGENTD_CONTEXT.draft". Check it with
`agent-cli context FILE`, and then move it over the file with `mv`. A command that still
writes into the file after the end of its tool can lose its change.

Messages that came after your copy stay. When the context changed in another way since
then, the program refuses the draft. Then start again from the present file.

exit code: 0 the file is good, 1 it is not, 2 a wrong command or no context
"""


def _path(session: str | None) -> Path | None:
    if session is not None:
        state = Settings.from_env(os.environ).state
        return Store(state).sessions / checked_name(session) / CONTEXT
    found = os.environ.get(FILE_VAR)
    return Path(found) if found else None


def main(argv: Sequence[str]) -> int:
    """The command ``agent-cli context``."""
    parser = argparse.ArgumentParser(
        prog="agent-cli context",
        description=HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("file", nargs="?", type=Path, help="a draft to check")
    parser.add_argument(
        "--largest", metavar="N", type=int, default=0, help="only the N largest parts"
    )
    parser.add_argument(
        "--session", metavar="NAME", help="another session than the one of this shell"
    )
    found = parser.parse_args(argv)
    try:
        path = _path(found.session)
    except StoreError as err:
        parser.error(str(err))
    file: Path | None = found.file or path
    if file is None:
        parser.error("this shell belongs to no turn with a context. Use --session NAME")
    try:
        data = file.read_bytes()
    except OSError as err:
        parser.error(f"cannot read {file}: {err.strerror}")
    own = found.session is None
    prompt = os.environ.get(PROMPT_VAR) if own else None
    limit = os.environ.get(LIMIT_VAR) if own else None
    try:
        messages, version = unstamped(data)
        print(f"file: {file}")
        size = size_of(messages)
        print(f"messages: {len(messages)}, about {size} tokens\n")
        print(listing(messages, prompt, found.largest))
        check(messages, prompt=prompt, limit=int(limit) if limit else None)
        if prompt:
            need_version(version)
    except BadContextError as err:
        print(f"\ncheck: refused. {err}")
        return 1
    print("\ncheck: good")
    return 0
