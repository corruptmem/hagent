"""The tools of the default agent, and the steps that the chat shows.

A refusal of the channel is the result of the tool, not an error of the run:
the model reads the code and decides what to do.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic_ai import ModelRetry, RunContext, TextOutput, Tool, ToolOutput
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import ToolDefinition

from hagent_agent import shell
from hagent_agent.answer import Answer, Post
from hagent_agent.channel import Channel, ChannelError, Item, Notify
from hagent_agent.trace import traceparent

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Turn:
    """The dependencies of a run: the channel and the inbox item. ``answer``
    is the text for the operator in a turn of the chat. ``reply`` is true when
    the operator waits for it. ``called`` is true after the first model call
    that worked."""

    channel: Channel
    item: Item
    answer: Answer | None = None
    reply: bool = False
    called: bool = False

    @property
    def quiet(self) -> bool:
        """True in a turn of the chat that nobody waits for."""
        return self.answer is not None and not self.reply


# What the model reads about a notice that did not go out as it asked.
NOTICES = {
    "limited": "limited: too many notices in the last hour, so none went out",
    "downgraded": "downgraded: it went out as a normal notice",
    "no_target": "no_target: the operator set no target for notices, so none went out",
    "none": "none went out",
}


# The refusals of the tools that do not fit the turn.
NOT_QUIET = (
    "Nobody waits for an answer in this turn, so `post_message` does not work and"
    " nothing was sent. Do the work first. Then end the turn with one call of"
    " `tell_operator`, or with `end_silently`."
)
NOT_REPLY = (
    "The operator waits for an answer in this turn, so `tell_operator` does not"
    " work and nothing was sent. Write the answer as plain text. When your text"
    " has the whole answer already, call `end_silently`. For a pin or a notice,"
    " use `post_message`."
)


async def _ask_channel(call: Callable[[], str]) -> str:
    try:
        return await asyncio.to_thread(call)
    except ChannelError as err:
        return f"The channel refused the call. code: {err.code}. {err.message}"


async def run_shell(
    command: str, summary: str, timeout_seconds: int = shell.DEFAULT_TIMEOUT
) -> str:
    """Run a shell command in this machine as root, with `bash -lc`.

    Args:
        command: The command line.
        summary: One line for the operator that says what the command does,
            for example "Read the sensor data of the last day". The chat shows
            it.
        timeout_seconds: The time limit, at most 600 s.

    Returns:
        The exit code, stdout and stderr. Output past 16 KiB is cut.
    """
    del summary  # ``Steps`` posts it before the command runs.
    # hagent-cli sends it, so the app counts its calls under this turn.
    context = traceparent()
    env = {} if context is None else {"TRACEPARENT": context}
    return await shell.run(command, timeout_seconds, env)


async def post_message(
    ctx: RunContext[Turn],
    text: str,
    title: str | None = None,
    pin: bool = False,
    notify: Notify | None = None,
) -> str:
    """Post a message to the operator chat now, apart from your answer. Use it
    for a pin, for a notice, or for a message before the end of a long turn.
    The chat also shows your answer, so do not repeat a message there. It works
    only when somebody waits for an answer or a result. Else use `tell_operator`.

    Args:
        text: The message, as Markdown.
        title: A short title. A pin and a notice show it.
        pin: Keep the message at the top of the chat until somebody unpins it.
        notify: Also send a notice to the phone of the operator. `critical`
            passes Do Not Disturb. Use it only for danger.
    """
    if ctx.deps.quiet:
        raise ModelRetry(NOT_QUIET)
    channel = ctx.deps.channel

    def call() -> str:
        found = channel.post(text, title=title, pin=pin, notify=notify)
        if ctx.deps.answer is not None:
            ctx.deps.answer.told.append(text)
        notice = str(found.raw.get("notice") or "none")
        told = f" Notice: {NOTICES.get(notice, notice)}." if notify or pin else ""
        return f"Posted {found.id}.{told}"

    return await _ask_channel(call)


async def ask_operator(
    ctx: RunContext[Turn],
    title: str,
    question: str,
    choices: list[str],
    expires_in_hours: float | None = None,
) -> str:
    """Ask the operator a question with 2 to 6 choices. The call does not
    wait. The answer comes later as an inbox item of the kind `answer`.

    Args:
        title: A short title of the question.
        question: The question, as Markdown.
        choices: The labels of the choices, at most 80 characters each.
        expires_in_hours: The question closes after this time. Without it, the
            question stays open.
    """
    expires_at = None
    if expires_in_hours is not None:
        end = datetime.now(UTC) + timedelta(hours=expires_in_hours)
        expires_at = end.isoformat()
    channel = ctx.deps.channel

    def call() -> str:
        found = channel.ask(question, choices, title=title, expires_at=expires_at)
        return f"Asked. The question is {found.id}. The answer comes as an inbox item."

    return await _ask_channel(call)


async def request_ha_scope(  # noqa: PLR0913, PLR0917 - the parts of a request
    ctx: RunContext[Turn],
    reason: str,
    read: list[str] | None = None,
    control: list[str] | None = None,
    services: list[str] | None = None,
    any_service: bool = False,
) -> str:
    """Ask the operator for more Home Assistant access. The call does not
    wait. The decision comes later as an inbox item of the kind
    `request_decision`. Ask only for what the job needs.

    Args:
        reason: Why the job needs the access. The operator reads it.
        read: What to read: entity IDs (`sensor.outdoor`) or domains (`sensor`).
        control: What to control: entity IDs or domains.
        services: Exact service names (`light.turn_on`). The grant gives
            exactly what you name: a control target needs a service that
            your scope permits, so name each service that the job calls.
        any_service: Ask for each service that is not indirect, on your
            control targets. Use it only when the job calls many services.
            Scripts, automations, scenes and other indirect services still
            need their exact names in `services`.
    """
    channel = ctx.deps.channel

    def call() -> str:
        found = channel.request_ha_scope(
            reason,
            read=read or (),
            control=control or (),
            services=services or (),
            any_service=any_service,
        )
        return f"Requested. The request is {found.id}, state {found.state}."

    return await _ask_channel(call)


# Each turn of the chat has the same tools in the same order. A provider caches
# a prompt from its start, and the tools come before the history. So a tool that
# does not fit the turn refuses. It is never hidden.
TOOLS: list[Tool[Turn]] = [
    Tool(run_shell, name="shell"),
    Tool(post_message),
    Tool(ask_operator),
    Tool(request_ha_scope),
]


def end_silently(ctx: RunContext[Turn]) -> None:
    """End the turn with no more text. Use it when the operator needs to know
    nothing new: nothing changed for them, or a message of this turn told
    them already. When nobody waits for an answer, the chat shows nothing, also
    not a text that you write beside this call. When the operator waits for an
    answer, write the answer first: the text of the turn is the answer.
    """
    turn = ctx.deps
    # A text that is there is the answer. A refusal makes the model write it
    # a second time.
    if turn.reply and not (turn.answer and turn.answer.text):
        msg = "The operator waits for an answer. End the turn with a text."
        raise ModelRetry(msg)


def tell_operator(
    ctx: RunContext[Turn],
    text: str,
    title: str | None = None,
    pin: bool = False,
    notify: Notify | None = None,
) -> Post | None:
    """End the turn with one message to the operator. Use it when the operator
    learns something that they do not know and that matters to them: a result
    that they wait for, a problem, or a change that you made. A check that
    found nothing is no such message: use `end_silently` then. The turn ends
    with this call, so do the work first and put everything into this message.
    It works only when nobody waits for an answer. Else your text is the answer.

    Args:
        text: The message, as Markdown.
        title: A short title. A pin and a notice show it.
        pin: Keep the message at the top of the chat until somebody unpins it.
        notify: Also send a notice to the phone of the operator. `critical`
            passes Do Not Disturb. Use it only for danger.
    """
    title = (title or "").strip() or None
    text = text.strip() or title or ""
    if ctx.deps.reply:
        if ctx.retry < ctx.max_retries:
            raise ModelRetry(NOT_REPLY)
        # The text of the last try is the answer: a lost answer is worse than
        # one with no pin.
        if ctx.deps.answer is not None and not ctx.deps.answer.text:
            ctx.deps.answer.take(text)
        return None
    return Post(text, title=title, pin=pin, notify=notify) if text else None


def _plain_text(ctx: RunContext[Turn], text: str) -> Post:
    """A plain text in a turn that nobody waits for. A model writes one by
    habit, so the model must first choose an end. The text of the last try
    goes to the chat: a lost message is worse than one too many."""
    if ctx.retry < ctx.max_retries:
        msg = (
            "This text did not reach the operator. When it tells them something"
            " new, for example a result, a problem or a change that you made,"
            " send it now with `tell_operator`. When it only says that nothing"
            " happened, call `end_silently`."
        )
        raise ModelRetry(msg)
    log.warning("%s: the model chose no end, so its text posts", ctx.deps.item.id)
    return Post(text.strip())


# How a turn of the chat ends. The two kinds have the same output tools, so a
# request has the same tools in both.
ENDS = [
    ToolOutput(tell_operator, name="tell_operator"),
    ToolOutput(end_silently, name="end_silently"),
]
# The operator waits: the text of the model is the answer.
REPLY_OUTPUT = [*ENDS, str]
# Nobody waits. ``TextOutput`` keeps the tool choice of the provider free: not
# each model permits a forced one, and a model that must call a tool can call the
# same one again and again.
QUIET_OUTPUT = [*ENDS, TextOutput(_plain_text)]


def step_text(tool: str, args: Mapping[str, Any]) -> str | None:
    """The step of a tool call, or ``None``. The other tools need no step:
    the chat shows their message, question or request."""
    if tool == "shell":
        return str(args.get("summary") or "").strip() or "Run a command"
    if tool in {"load_capability", "load_skill"}:
        return f"Read the skill {args.get('name') or args.get('id') or ''}".strip()
    return None


@dataclass
class EmptyEnd(AbstractCapability[Turn]):
    """Make an empty response a silent end in a chat turn that nobody waits
    for. Without it, the run asks for a text again, fails and comes back.
    Pydantic AI can take ``None`` as an output, but then the model gets a
    second tool for the same end."""

    async def after_model_request(
        self,
        ctx: RunContext[Turn],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        del request_context
        ctx.deps.called = True
        if (
            not ctx.deps.quiet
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


@dataclass
class Steps(AbstractCapability[Turn]):
    """Post a step before each tool call. The hook runs inside the span of the
    tool call, so the step links to this span."""

    async def before_tool_execute(
        self,
        ctx: RunContext[Turn],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        del tool_def
        text = step_text(call.tool_name, args)
        if text is not None:
            try:
                await asyncio.to_thread(ctx.deps.channel.step, text)
            except ChannelError as err:
                # A step is only information. It never stops the work.
                log.info("the step did not post: %s", err)
        return args
