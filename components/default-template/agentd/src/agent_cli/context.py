"""The context of the agent as a file that it can edit in a turn.

``context.json`` of the session has the messages of the last model call. It is a JSON
list with one message on each line. ``ContextFile`` writes it before each call. For the
first call of a turn, it waits for the answer: no tool ran before, and the provider can
refuse the saved history, so the file keeps that until then. When the agent changed the
file since the last call, the next call uses the changed messages and the ones that came
after them.

The program checks a changed file before it uses it (``check``). A bad one changes
nothing: the file gets the old content again, the bad one stays as
``context.refused.json``, and the meter of the next call tells the reason. When the
provider refuses the first call after an edit, the old messages come back too.

``agent-cli context`` lists the parts of the file and does the same check.
"""

from __future__ import annotations

import argparse
import asyncio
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
    estimate_token_count,
)

from agent_cli.edit import BadContextError, check, fingerprint, parse, prompt_text
from agent_cli.history import (
    CONTEXT,
    History,
    dump,
    line_of,
    not_open,
    without_reasoning,
    write_file,
)
from agent_cli.journal import log_cause
from agent_cli.settings import Settings
from agent_cli.store import Store, StoreError, checked_name
from agent_cli.tools import Turn

log = logging.getLogger(__name__)

REFUSED_FILE = "context.refused.json"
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
    one."""
    parts = [next((live for shown, live in old if shown == p), p) for p in new.parts]
    changed: Any = new
    message = not_open(replace(changed, parts=parts))
    if isinstance(message, ModelResponse) and not any(
        isinstance(p, ThinkingPart) for p in message.parts
    ):
        # OpenAI refuses the ID of a part without the reasoning before it.
        (message,) = without_reasoning([message])
    return message


def edited(
    data: bytes,
    shown: Sequence[bytes],
    live: Sequence[ModelMessage],
    *,
    prompt: str,
    limit: int,
) -> list[ModelMessage] | None:
    """The messages of the changed file ``data``. ``shown`` has the lines that the file
    had for the messages ``live``. ``None``: only the form changed. Raise
    ``BadContextError`` for a file that no call can use."""
    messages = parse(data)
    lines = [line_of(m) for m in messages]
    if lines == list(shown):
        return None
    check(messages, prompt=prompt, limit=limit)
    same = dict(zip(shown, live, strict=True))
    old: list[tuple[Any, Any]] = []
    for line, message in same.items():
        (before,) = ModelMessagesTypeAdapter.validate_json(b"[%s]" % line)
        old += zip(before.parts, message.parts, strict=True)
    return [
        same[line] if line in same else _live(message, old)
        for line, message in zip(lines, messages, strict=True)
    ]


def _unmeasured(message: ModelMessage) -> ModelMessage:
    """``message`` with no usage. The compaction would take the old size of the context
    from it."""
    if isinstance(message, ModelResponse) and message.usage.input_tokens:
        return replace(message, usage=RequestUsage())
    return message


@dataclass
class ContextFile(AbstractCapability[Turn]):
    """Holds the messages of one run and ``context.json`` together, and their size below
    ``target``. ``prompt`` is the text of the turn with the folder name ``turn``.
    ``notes`` are the lines for the next meter."""

    history: History
    turn: str
    prompt: str
    target: int
    notes: list[str]
    # The content of the file and its messages, one line each. ``None``: the program
    # could not write it, so a change of it means nothing.
    _data: bytes | None = field(default=None, init=False)
    _lines: list[bytes] = field(default_factory=list, init=False)
    # The messages of the first call, until the provider took them.
    _first: list[ModelMessage] | None = field(default=None, init=False)
    _begun: bool = field(default=False, init=False)
    # The messages from before an edit that no call used yet.
    _undo: list[ModelMessage] | None = field(default=None, init=False)
    _back: list[ModelMessage] | None = field(default=None, init=False)

    @property
    def limit(self) -> int:
        """The most tokens of an edited file. The compaction would cut a larger one."""
        return 2 * self.target

    @property
    def env(self) -> dict[str, str]:
        """For ``agent-cli context`` in the shell of the agent."""
        return {
            FILE_VAR: str(self.history.path),
            PROMPT_VAR: fingerprint(self.prompt),
            LIMIT_VAR: str(self.limit),
        }

    async def before_model_request(
        self, ctx: RunContext[Turn], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        before = list(ctx.messages)
        self._undo = self._back = None
        found = await asyncio.to_thread(self.changed, before)
        if found is not None:
            self._undo = before
            ctx.messages[:] = found
            request_context = replace(request_context, messages=list(found))
        guard: TieredCompaction[Turn] = compaction(self.target)
        request_context = await guard.before_model_request(ctx, request_context)
        if self._begun:
            await asyncio.to_thread(self._write, list(ctx.messages), ctx.deps)
        else:
            self._first = list(ctx.messages)
        return request_context

    async def after_model_request(
        self,
        ctx: RunContext[Turn],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        del request_context
        if self._first is not None:
            first, self._first, self._begun = self._first, None, True
            await asyncio.to_thread(self._write, first, ctx.deps)
        return response

    async def prepare_model_request(
        self, ctx: RunContext[Turn], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        del ctx
        if self._back is None:
            return request_context
        return replace(request_context, messages=list(self._back))

    async def on_model_request_error(
        self,
        ctx: RunContext[Turn],
        *,
        request_context: ModelRequestContext,
        error: Exception,
    ) -> ModelResponse:
        """The provider refused the first call after an edit: take the old messages."""
        del request_context
        status = error.status_code if isinstance(error, ModelHTTPError) else None
        if self._undo is None or status not in CONTENT_REFUSED:
            raise error
        bad = self._data
        self._back, self._undo = self._undo, None
        ctx.messages[:] = self._back
        await asyncio.to_thread(self._refuse, bad or b"", "the provider refused it")
        await asyncio.to_thread(self._write, list(self._back), ctx.deps)
        raise RetryModelRequest from error

    def changed(self, messages: Sequence[ModelMessage]) -> list[ModelMessage] | None:
        """The messages with the edit of the agent, or ``None`` with no good edit. The
        first ones of ``messages`` are the ones of the file."""
        if self._data is None:
            return None
        try:
            data = self.history.path.read_bytes()
        except OSError as err:
            self._refuse(b"", f"the file is not there ({err.strerror})")
            return None
        if data == self._data:
            return None
        count = len(self._lines)
        try:
            found = edited(
                data,
                self._lines,
                messages[:count],
                prompt=fingerprint(self.prompt),
                limit=self.limit,
            )
        except BadContextError as err:
            self._refuse(data, str(err))
            return None
        if found is None:
            return None
        was, now = (estimate_token_count(m) for m in (messages[:count], found))
        self.notes.append(f"context edit: used. About {was} tokens became {now}")
        return [_unmeasured(m) for m in (*found, *messages[count:])]

    def _refuse(self, data: bytes, why: str) -> None:
        """Keep the bad file, and tell the agent. ``_write`` or the end of the turn
        brings the old content back."""
        text = f"context edit: refused, nothing changed. Cause: {why}"
        log.warning("refused a changed context")
        if data:
            path = self.history.path.with_name(REFUSED_FILE)
            try:
                write_file(path, data)
                text += f". Your file is {path}"
            except OSError as err:
                log.warning("cannot keep the refused context: %s", log_cause(err))
        self.notes.append(text)

    def _write(self, messages: list[ModelMessage], turn: Turn) -> None:
        """A full disk never stops the turn."""
        try:
            self._lines = self.history.show(
                messages, self.turn, lost=turn.lost, first=not turn.past
            )
            self._data = dump(self._lines)
            turn.lost = ""
        except OSError as err:
            self._data = None
            log.warning("cannot write the context: %s", log_cause(err))
            self.notes.append(
                "context edit: not possible now, the program cannot write the file"
            )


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
    return estimate_token_count([replace(whole, parts=[part])])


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
remove whole messages. Keep each tool call together with its result, and keep the prompt
of this turn. Your next model call uses the file. A bad file changes nothing, and the
meter tells you why. A FILE in place of the context is a draft: check it here, and then
copy it over the context.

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
        messages = parse(data)
        print(f"file: {file}")
        size = estimate_token_count(messages)
        print(f"messages: {len(messages)}, about {size} tokens\n")
        print(listing(messages, prompt, found.largest))
        check(messages, prompt=prompt, limit=int(limit) if limit else None)
    except BadContextError as err:
        print(f"\ncheck: refused. {err}")
        return 1
    print("\ncheck: good")
    return 0
