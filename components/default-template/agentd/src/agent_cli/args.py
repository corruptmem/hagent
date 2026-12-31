"""The command line of ``agent-cli``."""

from __future__ import annotations

import argparse
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_cli.store import Fork, StoreError, checked_name

EPILOG = """\
agent-cli context lists the parts of the context of this turn: agent-cli context --help

Without --prompt and --inbox, each line of stdin is one prompt, and the session goes on
until stdin ends. With --json, a line of stdin is {"type": "prompt", "text": "..."} or
{"type": "stop"}, and each line of stdout is one event.

exit code: 0 it worked, 1 the turn failed, 2 a wrong command or a session or an inbox
that this process cannot use
"""


@dataclass(frozen=True, slots=True)
class Reply:
    """Where the answer goes when the item or the prompt has no place of its own:
    ``stdout``, ``operator`` or the ``inbox`` with the name ``inbox``. ``None`` in its
    place: nowhere."""

    kind: str
    inbox: str = ""


STDOUT = Reply("stdout")
NOWHERE = "none"


@dataclass(frozen=True, slots=True)
class Options:
    """The command. ``name`` is the session of ``new``, ``resume`` or ``open``."""

    new: str | None = None
    resume: str | None = None
    open: str | None = None
    fork: Fork | None = None
    ephemeral: bool = False
    one: bool = False
    prompt: str | None = None
    inbox: str | None = None
    json: bool = False
    no_tty: bool = False
    default_reply: Reply | None = None
    instructions: Path | None = None
    model: str | None = None
    effort: str | None = None
    max_time: int | None = None
    max_requests: int | None = None
    max_cost: float | None = None


def _session(text: str) -> str:
    return _name(text, "session")


def _inbox(text: str) -> str:
    return _name(text, "inbox")


def _name(text: str, what: str) -> str:
    try:
        return checked_name(text, what)
    except StoreError as err:
        raise argparse.ArgumentTypeError(str(err)) from None


def _count(text: str) -> int:
    if not text.isascii() or not text.isdigit() or int(text) < 1:
        msg = f"{text!r} is no whole number above 0"
        raise argparse.ArgumentTypeError(msg)
    return int(text)


def _usd(text: str) -> float:
    try:
        found = float(text)
    except ValueError:
        found = 0.0
    if not math.isfinite(found) or found <= 0:
        msg = f"{text!r} is no number of USD above 0"
        raise argparse.ArgumentTypeError(msg)
    return found


def _reply(text: str) -> Reply:
    kind, sep, name = text.partition(":")
    if kind == "inbox" and sep:
        return Reply("inbox", _inbox(name))
    if text in {"stdout", "operator", NOWHERE}:
        return Reply(text)
    msg = f"{text!r} is not stdout, operator, inbox:NAME or none"
    raise argparse.ArgumentTypeError(msg)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-cli",
        description="An agent in this machine: one process for one session.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    session = parser.add_argument_group("session")
    which = session.add_mutually_exclusive_group()
    which.add_argument(
        "--new", metavar="NAME", type=_session, help="a new session (default: any name)"
    )
    which.add_argument(
        "--continue",
        dest="resume",
        metavar="NAME",
        type=_session,
        help="a session that exists",
    )
    which.add_argument(
        "--session",
        dest="open",
        metavar="NAME",
        type=_session,
        help="this session; make it when it does not exist",
    )
    which.add_argument(
        "--ephemeral", action="store_true", help="a session that leaves nothing"
    )
    session.add_argument(
        "--fork",
        metavar="NAME",
        type=_session,
        help="start the new session with the history of this one",
    )
    session.add_argument(
        "--turn",
        metavar="ID",
        help="with --fork: only up to this turn (default: the last finished one)",
    )
    work = parser.add_argument_group("work")
    work.add_argument(
        "--prompt", metavar="TEXT", help="the first prompt; - reads it from stdin"
    )
    work.add_argument(
        "--inbox", metavar="NAME", type=_inbox, help="take the items of this inbox"
    )
    work.add_argument(
        "--one", action="store_true", help="one turn, then print its result and exit"
    )
    work.add_argument(
        "--default-reply",
        metavar="PLACE",
        type=_reply,
        help="stdout (the default), operator, inbox:NAME or none: where the answer"
        " goes when the prompt or the item has no place of its own",
    )
    work.add_argument(
        "--json", action="store_true", help="JSON lines on stdin and on stdout"
    )
    work.add_argument(
        "--no-tty",
        action="store_true",
        help="do not show the status in the terminal (OSC 7501)",
    )
    agent = parser.add_argument_group("agent")
    agent.add_argument(
        "--instructions", metavar="FILE", type=Path, help="the instructions (a file)"
    )
    agent.add_argument("--model", metavar="KEY", help="for example openai/gpt-5.2")
    agent.add_argument("--effort", metavar="LEVEL", help="the reasoning effort")
    agent.add_argument(
        "--max-time", metavar="SECONDS", type=_count, help="for each turn"
    )
    agent.add_argument(
        "--max-requests", metavar="N", type=_count, help="model calls for each turn"
    )
    agent.add_argument(
        "--max-cost",
        metavar="USD",
        type=_usd,
        help="for the whole session, also after a restart; no call starts past it",
    )
    return parser


def parse(argv: Sequence[str]) -> Options:
    """The checked command. A wrong one ends the program with the code 2."""
    parser = _parser()
    found = parser.parse_args(argv)
    if found.turn and not found.fork:
        parser.error("--turn needs --fork")
    if found.fork and (found.resume or found.open):
        parser.error("--fork makes a new session: use it with --new or --ephemeral")
    if found.one and found.prompt is not None and found.inbox:
        parser.error("--one takes its turn from --prompt or from --inbox, not both")
    if found.one and found.prompt is None and not found.inbox:
        parser.error("--one needs --prompt or --inbox")
    if found.prompt is not None and not found.prompt.strip():
        parser.error("--prompt is empty")
    reply = found.default_reply
    if reply is not None and reply.kind == "inbox" and reply.inbox == found.inbox:
        parser.error("--default-reply names the inbox that this session reads")
    if found.instructions is not None and not found.instructions.is_file():
        parser.error(f"there is no file {found.instructions}")
    if reply is None:
        reply = STDOUT
    elif reply.kind == NOWHERE:
        reply = None
    names = Options.__dataclass_fields__.keys() - {"fork", "default_reply"}
    return Options(
        **{name: getattr(found, name) for name in names},
        fork=Fork(found.fork, found.turn) if found.fork else None,
        default_reply=reply,
    )
