"""The rescue of a context that the model does not take.

The model alone manages its context: no program makes it shorter. A call can still fail
because of its content (``fault_of``): it is too long, the provider blocks it, or it
refuses it with an unknown cause. Then the same call fails for ever. So two things
happen, in this order:

1. **The attempt.** The model gets its context without the newest message, which did
   not fit. Its text is in a file, and a note tells what happened. The model makes its
   context smaller, and the work goes on. A call that is too long also needs room for
   the attempt, so the newest results of tools go out until there is some.
2. **The reset.** When that fails, a new context starts. It has only the item of the
   turn and a note with the path of the old context.

Each of the two gets into ``context.json`` only after the provider took a call with it.
So a crash, a stop or another error in between changes nothing, and a wrong setting
that makes each call fail never costs the history.

A turn has one reset and a few attempts. After that the item fails. An error that has
nothing to do with the content (a budget, a limit, a key, the network, the provider)
starts no rescue. There is one exception: a call that needs more than the whole budget
of a day, also with the smallest output (``spending``). No day can pay it, so it counts
as too long. When a new context needs too much too, the budget is too small for the
model. Then there is no reset.
"""

from __future__ import annotations

import enum
import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic_ai.exceptions import (
    ContentFilterError,
    ModelAPIError,
    ModelAuthenticationError,
    ModelContextWindowExceededError,
    ModelHTTPError,
    ModelNotFoundError,
    ModelQuotaExceededError,
    ModelSchemaTooComplexError,
    UnexpectedModelBehavior,
)
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from agent_cli.channel import PROMPT, Item, one_line
from agent_cli.edit import fingerprint, prompt_at, size_of, unmeasured
from agent_cli.files import media_tokens, without_files
from agent_cli.history import History, without_reasoning
from agent_cli.journal import log_cause
from agent_cli.models import BlockedError, above_budget, budget_spent
from agent_cli.store import TurnFolder

log = logging.getLogger(__name__)


class Fault(enum.Enum):
    """Why the provider does not take the content of a call."""

    TOO_LONG = "too long"
    # It costs more than the budget of a whole day, also with the smallest output.
    TOO_DEAR = "too dear"
    BLOCKED = "blocked"
    # An unknown cause. It counts only after the same call failed a second time.
    REFUSED = "refused"


LONG = frozenset({Fault.TOO_LONG, Fault.TOO_DEAR})
TOO_LARGE = 413
RATE_LIMITED = 429
# The statuses that the content of a call can cause. OpenRouter blocks with 403.
CONTENT = frozenset({400, TOO_LARGE, 422})
FORBIDDEN = 403
# What the providers write, in lower case. OpenRouter puts the error of the provider
# into the body of its own one. ``ModelContextWindowExceededError`` covers most of the
# first kind.
LONG_TEXTS = (
    "context_length_exceeded",
    "context length",
    "context window",
    "context limit",
    "prompt is too long",
    "input is too long",
    "input token count",
    "too many tokens",
    "reduce the length",
    "request_too_large",
    "request too large",
)
# A limit of tokens for a minute is no window. It counts only when this one request is
# larger than the whole limit: then no wait helps (OpenAI).
RATE_TEXTS = ("rate_limit", "rate limit", "per min")
RATE_AMOUNTS = re.compile(r"\blimit:?\s*([\d,]+).*?\brequested:?\s*([\d,]+)", re.DOTALL)
BLOCK_TEXTS = (
    "invalid_prompt",
    "content_policy",
    "content policy",
    "content_filter",
    "content filter",
    "usage polic",
    "moderation",
    "flagged",
    "safety system",
    "safety reasons",
    "safety_violation",
)
# A response with no output that ended because the window was full (Anthropic).
WINDOW_FULL = "model_context_window_exceeded"

# The attempts of one turn. Each one needs a context that became clearly smaller after
# the last one.
MOST_ATTEMPTS = 3
# An attempt worked when the messages have at most this part of the size that did not
# fit, in percent.
GOAL = 70
# The room that the attempt gets, in tokens, and the most part of the context for it.
ROOM = 8000
ROOM_PART = 8
# A smaller result stays where it is.
SMALL = 200
# A longer prompt goes into a file when the context has no room for it.
SHORT_PROMPT = 1500
# The old context, in the folder of the turn that started a new one.
OLD_CONTEXT = "context.before-reset.json"

TELLS = {
    Fault.TOO_LONG: "was too long for the model",
    Fault.TOO_DEAR: "cost more for one call than the budget of a whole day",
    Fault.BLOCKED: "had a text that the model provider blocks",
    Fault.REFUSED: "was refused by the model provider again and again",
}
# The cause of a failure, for the operator and for the history.
CAUSES = {
    Fault.TOO_LONG: "the context is too long for the model",
    Fault.TOO_DEAR: "one model call costs more than the budget of a whole day",
    Fault.BLOCKED: "the model provider blocks a text in the context",
    Fault.REFUSED: "the model provider refuses the content of the call",
}
# What the operator reads.
NEW_CONTEXT = (
    "I started a new, empty context while I worked on {what}, because the old one"
    " {why}. I kept the old one and can look things up in it."
)
ALSO_NEW = "It also failed in a new, empty context, so I do not try it again."
MAX_QUOTE = 60


def filtered(response: ModelResponse) -> bool:
    """True when the provider blocked the whole answer. Pydantic AI then raises
    ``ContentFilterError``."""
    return response.finish_reason == "content_filter" and not any(
        isinstance(p, ToolCallPart) or (isinstance(p, TextPart) and p.content.strip())
        for p in response.parts
    )


def named(item: Item) -> str:
    """``item`` for the operator. Only a message of this chat shows its text: the one of
    a room is not for each reader of the chat."""
    text = " ".join(str(item.data.get("text") or "").split())
    if item.kind not in {"message", PROMPT} or not text:
        return f"the item {item.id} ({item.kind})"
    return f'the message "{one_line(text, MAX_QUOTE)}"'


def fault_of(
    err: BaseException | None,
    seen: Sequence[ModelMessage] = (),
) -> Fault | None:
    """The fault of the content that ``err`` tells, or ``None`` for another error.
    ``seen`` has the messages of the run."""
    if isinstance(err, BlockedError):
        err = err.__cause__
    if isinstance(err, ContentFilterError):
        return Fault.BLOCKED
    if isinstance(err, UnexpectedModelBehavior):
        last = seen[-1] if seen else None
        details = last.provider_details if isinstance(last, ModelResponse) else None
        full = (details or {}).get("finish_reason") == WINDOW_FULL
        return Fault.TOO_LONG if full else None
    if not isinstance(err, ModelAPIError):
        return None
    if budget_spent(err):
        return Fault.TOO_DEAR if above_budget(err) else None
    return _fault_of_call(err)


def _fault_of_call(err: ModelAPIError) -> Fault | None:
    others = (
        ModelAuthenticationError,
        ModelNotFoundError,
        ModelQuotaExceededError,
        ModelSchemaTooComplexError,
    )
    if isinstance(err, others):
        return None
    # No status: an error inside an open stream.
    status = err.status_code if isinstance(err, ModelHTTPError) else None
    text = _text_of(err)
    if status == RATE_LIMITED or (
        status is None and any(t in text for t in RATE_TEXTS)
    ):
        found = RATE_AMOUNTS.search(text)
        limit, asked = (_number(n) for n in found.groups()) if found else (0, 0)
        return Fault.TOO_LONG if asked > limit else None
    if (
        isinstance(err, ModelContextWindowExceededError)
        or status == TOO_LARGE
        or (status in {None, *CONTENT} and any(t in text for t in LONG_TEXTS))
    ):
        return Fault.TOO_LONG
    if status in {None, FORBIDDEN, *CONTENT} and any(t in text for t in BLOCK_TEXTS):
        return Fault.BLOCKED
    return Fault.REFUSED if status in CONTENT else None


def _number(text: str) -> int:
    return int(text.replace(",", "") or 0)


def _text_of(err: ModelAPIError) -> str:
    """All that the provider says about ``err``, in lower case."""
    try:
        body = json.dumps(err.body, default=str)
    except (TypeError, ValueError):
        body = str(err.body)
    codes = (err.provider_error_code, err.provider_error_type)
    return " ".join([*(c for c in codes if c), str(err), body]).lower()


@dataclass(frozen=True, slots=True)
class Step:
    """What the next run of the turn gets. ``goes_on``: ``history`` ends with a request
    of this turn, so no prompt comes after it. Else ``text`` is the prompt. ``lost`` is
    the text for the operator."""

    history: list[ModelMessage]
    text: str
    goes_on: bool = False
    lost: str = ""


@dataclass
class Rescue:
    """The rescue of one turn with the prompt ``prompt``. ``careful``: the operator
    chose the model or the effort for this message. That is a likely cause too, and a
    choice for one turn never costs history."""

    item: Item
    folder: TurnFolder
    history: History
    prompt: str
    # The file with the whole result of a tool call of this turn, by its ID.
    kept: Mapping[str, Path] = field(default_factory=dict)
    careful: bool = False
    # The next refusal with an unknown cause counts.
    again: bool = field(default=False, init=False)
    # The provider did not take the context of the last step yet.
    open: bool = field(default=False, init=False)
    # Nothing helped, so the item fails.
    over: bool = field(default=False, init=False)
    # Also a call with no old context costs more than the budget of a day.
    small_budget: bool = field(default=False, init=False)
    _reset: bool = field(default=False, init=False)
    _fault: Fault | None = field(default=None, init=False)
    # The kinds that had their attempt, as ``fault in LONG``.
    _tried: set[bool] = field(default_factory=set, init=False)
    _attempts: int = field(default=0, init=False)
    # The attempt that did not work yet. ``_goal`` is the size that it must reach. An
    # attempt after a blocked text has none: it works with the first good call.
    _trying: bool = field(default=False, init=False)
    _goal: int | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.again = self.careful

    def took(self, messages: Sequence[ModelMessage]) -> None:
        """The provider took a call with ``messages``."""
        self.again = self.open = False
        if self._goal is None or size_of(messages) <= self._goal:
            self._trying = False
            if self._goal is not None:
                # The context is clearly smaller, so another overflow is a new one.
                self._tried.discard(True)

    @property
    def reset(self) -> bool:
        """This turn started a new context."""
        return self._reset

    def repeats(self, err: Exception) -> bool:
        """True when the same call must run once more: one refusal with an unknown
        cause proves nothing."""
        if self.again or fault_of(err) is not Fault.REFUSED:
            return False
        self.again = True
        return True

    def next(
        self,
        err: Exception,
        *,
        seen: Sequence[ModelMessage],
        taken: Sequence[ModelMessage],
        past: list[ModelMessage],
        text: str,
    ) -> Step | None:
        """The next step after a run that failed with ``err``. ``None``: there is none.
        ``seen`` has the messages of the run, ``past`` its history and ``text`` its
        prompt. ``taken`` is the last input of the turn that the provider took."""
        fault = self._fault = fault_of(err, seen)
        # No note and no answer has this text: it can have what the provider blocks.
        self.folder.keep_text("model-error.txt", str(err.__cause__ or err))
        if fault is None or (self.careful and not taken):
            self.small_budget = fault is Fault.TOO_DEAR
            return None
        step = None
        # A new context that never worked gets no attempt: the item is the cause.
        new = self._reset and self.open
        if not new:
            step = self._attempt(fault, seen, past, text)
        if step is None and not (self._reset or self.careful) and (past or taken):
            step = self._new(fault)
        if step is not None:
            self.open = True
            return step
        if fault is Fault.TOO_DEAR and (new or not (past or taken)):
            # The old context is not the cause, so it stays the present one.
            self.small_budget = True
            self._take_back()
        # With no call that worked, an unknown cause can be a setting that the operator
        # can repair. Then the item waits as with each other refused call.
        setting = fault is Fault.REFUSED and not taken
        self.over = not (self.careful or setting)
        return None

    # -------------------------------------------------------------- the attempt

    def _attempt(
        self,
        fault: Fault,
        seen: Sequence[ModelMessage],
        past: list[ModelMessage],
        text: str,
    ) -> Step | None:
        long = fault in LONG
        if self._trying or long in self._tried or self._attempts >= MOST_ATTEMPTS:
            # Also another error ends an attempt that did not work.
            return None
        messages = list(seen)
        while messages and isinstance(messages[-1], ModelResponse):
            # The broken or blocked answer to the call.
            messages.pop()
        place = prompt_at(messages, fingerprint(text))
        first = not messages or place == len(messages) - 1
        prompt = self._without_prompt(long=long) if first else ""
        if prompt is None:
            return None
        whole = messages or past
        size = size_of(whole)
        goal = size * GOAL // 100
        room = min(ROOM, size // ROOM_PART) if long else 0
        kept = past if first else messages
        if not long:
            kept = _old_reasoning_out(kept, None if first else place)
        bare = [unmeasured(without_files(m)) for m in kept]
        short, count = self._shorter(
            bare,
            room - media_tokens(kept),
            all_of_last=not first and not long,
        )
        note = _note(fault, count, prompt, goal=0 if size_of(short) <= goal else goal)
        self._tried.add(long)
        self._attempts += 1
        self._trying, self._goal = True, goal if long else None
        if first:
            return Step(short, note)
        last: Any = short[-1]
        short[-1] = replace(last, parts=[*last.parts, UserPromptPart([note])])
        return Step(short, text, goes_on=True)

    def _without_prompt(self, *, long: bool) -> str | None:
        """What stands in the place of the prompt of the turn. ``None``: the program
        cannot write its file."""
        about = f"the inbox item {self.item.id} ({self.item.kind})"
        if long and len(self.prompt) <= SHORT_PROMPT:
            return f"This is the prompt of this turn, {about}:]\n\n{self.prompt}"
        path = self.folder.keep_text("prompt.txt", self.prompt)
        if path is None:
            return None
        return (
            f"The newest message is the prompt of this turn, {about}. It is not here."
            f" All of its text is in {path}, as your program wrote it. Read it in"
            " parts, and then do its work.]"
        )

    def _shorter(
        self, messages: list[ModelMessage], room: int, *, all_of_last: bool
    ) -> tuple[list[ModelMessage], int]:
        """``messages`` with a short text in place of the newest results of tools, until
        ``room`` tokens are free, and the number of these results. With
        ``all_of_last``, each result of the last message goes."""
        freed = count = 0
        found = list(messages)
        for index in range(len(found) - 1, -1, -1):
            message = found[index]
            must = all_of_last and index == len(found) - 1
            # Results that came together go together: nobody knows which one is bad.
            if not isinstance(message, ModelRequest) or (freed >= room and not must):
                continue
            parts: list[Any] = []
            for part in message.parts:
                # A subclass is a record of Pydantic AI.
                if type(part) is ToolReturnPart:
                    size = size_of([replace(message, parts=[part])])
                    if must or size > SMALL:
                        short = self._place_of(part, size)
                        freed += size - size_of([replace(message, parts=[short])])
                        count += 1
                        parts.append(short)
                        continue
                parts.append(part)
            found[index] = replace(message, parts=parts)
        return found, count

    def _place_of(
        self, part: ToolReturnPart[Any, Any], size: int
    ) -> ToolReturnPart[Any, Any]:
        # Never a path from the text: a command can write what it wants.
        path = self.kept.get(part.tool_call_id) or self.folder.keep_output(
            "result.txt", part.model_response_str().encode(errors="replace")
        )
        turns = self.history.path.parent / "turns"
        where = (
            f"All of it is in {path}"
            if path
            else f"The `turn.jsonl` of its turn has it, below {turns}"
        )
        note = f"[Your program took this result out: about {size} tokens. {where}.]"
        return replace(part, content=note)

    # ---------------------------------------------------------------- the reset

    def _new(self, fault: Fault) -> Step | None:
        """A new context. The old one stays beside the steps of the turn. When the
        program cannot keep it, there is no reset."""
        folder = self.folder.path
        if folder is None:
            return None
        old = folder / OLD_CONTEXT
        try:
            self.history.keep_as(old)
        except OSError as err:
            log.warning("no new context, the old one cannot stay: %s", log_cause(err))
            return None
        self._reset = True
        # The new context has its own attempt.
        self._tried.clear()
        self._trying = False
        why = TELLS[fault]
        note = (
            f"[Your program: this is a new, empty context, because the old one {why}."
            f" The old context is in {old}. List its parts"
            f" with `agent-cli context {old}`, and read only the parts that you need:"
            " the text that caused this can be in it.\n"
            f"You worked on the inbox item {self.item.id} ({self.item.kind}), and its"
            " prompt is below. You can have done a part of its work already, also"
            f" messages that you sent. So first look at the end of {folder}/turn.jsonl,"
            " which has each step, and do nothing a second time. Then go on with this"
            " item. Your program tells the operator about the new context.]"
        )
        lost = NEW_CONTEXT.format(what=named(self.item), why=why)
        return Step([], f"{note}\n\n{self.prompt}", lost=lost)

    def _take_back(self) -> None:
        """End a reset whose new context no provider took. ``context.json`` still is the
        old one, so only its second name goes."""
        self._reset = False
        if self.folder.path is None:
            return
        try:
            (self.folder.path / OLD_CONTEXT).unlink(missing_ok=True)
        except OSError as err:
            log.warning("the copy of the context stays: %s", log_cause(err))

    def about(self, step: Step) -> Mapping[str, Any]:
        """The step for the record of the turn."""
        old = self.folder.path / OLD_CONTEXT if self.folder.path else None
        new = bool(step.lost)
        return {
            "step": "reset" if new else "attempt",
            "reason": CAUSES[self._fault] if self._fault else "",
            **({"path": str(old)} if new else {}),
        }


def _old_reasoning_out(
    messages: list[ModelMessage], end: int | None
) -> list[ModelMessage]:
    """``messages`` with no reasoning before the message ``end``. Nobody can read it,
    and a provider refuses the one of another account. Anthropic needs the reasoning of
    the turn that runs."""
    end = len(messages) if end is None else end
    return [*without_reasoning(messages[:end]), *messages[end:]]


def _note(fault: Fault, count: int, prompt: str, *, goal: int) -> str:
    """The note of the attempt. ``count`` results are out, ``prompt`` stands for the
    prompt of the turn, and ``goal`` is the size to reach, or 0."""
    long = fault in LONG
    said = (
        "your context costs more for one call than your budget of a whole day"
        if fault is Fault.TOO_DEAR
        else "your next call caused the context to overflow"
        if long
        else "the model provider blocked a text in your next call"
        if fault is Fault.BLOCKED
        else "the model provider refused the content of your next call"
    )
    lines = [f"[Your program: {said}."]
    if count:
        lines.append(
            f"The newest results of your tools ({count}) are not here any more. A short"
            " text in the place of each one tells where all of it is. Do not read such"
            " a file as a whole again, only the parts that you need."
        )
    if not long:
        lines.append(
            "Something in the newest message can be the cause. Go on without it, or"
            " tell in your answer what you could not read."
        )
    elif goal:
        lines.append(
            "You have one attempt to make your context smaller. Do it now, before all"
            f" other work: to less than {goal} tokens of `messages` in the meter. List"
            " the parts with `agent-cli context --largest 10`, and read"
            " `agent-cli context --help`. First write what you must still know into a"
            " file. Keep the last words of the operator, and the prompt of this turn."
        )
    lines.append(
        "When this happens again, this turn goes on in a new, empty context, or it"
        " fails." + ("" if prompt else " Now go on with the work of this turn.]")
    )
    if prompt:
        lines.append(prompt)
    return " ".join(lines)
