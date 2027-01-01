"""The tools ``attach_file``, with which the model looks at an image or a PDF,
``show_file``, which shows a file to the operator in the answer, and ``reply``, which
sends a message (``ways``).

The shell gives only text. A file stays in the history until its turn ends, and
then the history keeps only its name. hagent reserves the budget of a model call
by the size of the request, so a file that stays could stop each later turn. A
model that sees no images also gets no old ones.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from pydantic_ai import BinaryContent, ModelRetry, RunContext
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart

from agent_cli.channel import ChannelError, ChannelUnavailableError
from agent_cli.journal import log_cause

log = logging.getLogger(__name__)

# Anthropic takes an image of 5 MB after base64, which adds a third.
MAX_FILE = 3_500_000
MAX_TURN = 10_000_000
# The limits of the app for one file, and for the files of one message.
MAX_SHOWN = 25 * 1024 * 1024
MAX_FILES = 10
PICTURES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
FORGOTTEN = (
    "[You saw this file in an earlier turn. The chat does not keep files. To see it"
    " again, attach it again.]"
)
SMALLER = (
    " Make it smaller first, for example with Pillow: `uv run --with pillow python`."
)


# About how many tokens a file has. The providers count an image by its size in pixels:
# 1,000 to 4,800 tokens for a large one. A page of a PDF is its text and an image.
IMAGE_TOKENS = 2000
PAGE_TOKENS = 3000
_PAGE = re.compile(rb"/Type\s*/Page\b")
# For a PDF that hides its pages in a compressed part.
PAGE_BYTES = 200_000


def media_type(data: bytes) -> str | None:
    """The type of an image or a PDF from its first bytes, as a name can be
    wrong. Each provider takes these types."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    starts = {
        b"\x89PNG\r\n\x1a\n": "image/png",
        b"\xff\xd8\xff": "image/jpeg",
        b"GIF87a": "image/gif",
        b"GIF89a": "image/gif",
        b"%PDF-": "application/pdf",
    }
    return next(
        (kind for start, kind in starts.items() if data.startswith(start)), None
    )


def _files(messages: Sequence[ModelMessage]) -> Iterator[BinaryContent]:
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolReturnPart) and isinstance(part.content, list):
                yield from (c for c in part.content if isinstance(c, BinaryContent))


def media_tokens(messages: Sequence[ModelMessage]) -> int:
    """About how many tokens the files of ``attach_file`` in ``messages`` have."""
    return sum(
        (len(_PAGE.findall(f.data)) or 1 + len(f.data) // PAGE_BYTES) * PAGE_TOKENS
        if f.media_type == "application/pdf"
        else IMAGE_TOKENS
        for f in _files(messages)
    )


def _read(path: Path, limit: int = MAX_FILE) -> bytes:
    try:
        if not path.is_file():
            msg = f"There is no file {path}."
            raise ModelRetry(msg)
        with path.open("rb") as file:
            return file.read(limit + 1)
    except OSError as err:
        msg = f"Cannot read {path}: {err.strerror}."
        raise ModelRetry(msg) from err


async def attach_file(ctx: RunContext[Any], path: str) -> list[str | BinaryContent]:
    """Look at an image (PNG, JPEG, GIF, WebP) or a PDF of this machine. Only you see
    it, until this turn ends. "How you answer" tells how to show a file to
    the operator. This tool cannot open a text file: read that in the shell.

    Args:
        path: The absolute path of the file, at most 3.5 MB. A smaller file
            costs less.
    """
    data = await asyncio.to_thread(_read, Path(path))
    kind = media_type(data)
    if kind is None:
        msg = "This is no image and no PDF. Read a text file in the shell."
        raise ModelRetry(msg)
    if len(data) > MAX_FILE:
        msg = f"This file has more than {MAX_FILE / 1e6} MB.{SMALLER}"
        raise ModelRetry(msg)
    if sum(len(f.data) for f in _files(ctx.messages)) + len(data) > MAX_TURN:
        msg = f"The files of this turn have more than {MAX_TURN / 1e6:.0f} MB together."
        raise ModelRetry(msg + SMALLER)
    return [path, BinaryContent(data=data, media_type=kind)]


async def show_file(ctx: RunContext[Any], path: str) -> str:
    """Show a file of this machine to the operator, in your answer of this turn. The
    chat shows an image (PNG, JPEG, GIF, WebP) as a picture below the text of the
    answer, and each other file as a download, also an
    image with more than 50 megapixels. Then end the turn with that text.

    Args:
        path: The absolute path of the file, at most 25 MB.
    """
    _takes_files(ctx.deps, 1)
    name, real, data = await _load(path)
    found = await _upload(ctx.deps, name, data)
    ctx.deps.answer.files.append(str(found["id"]))
    how = _how(found)
    return f"Your answer will have {name} ({real}) as {how}. Now write the answer."


def _takes_files(turn: Any, count: int) -> None:
    """Refuse ``count`` more files when the answer does not take them."""
    answer = turn.answer
    if not turn.reply or answer is None or answer.place != "operator":
        msg = (
            "This turn has no answer in the chat with the operator. Send the file with"
            " `hagent-cli file upload` and `hagent-cli message post --attach`. A room"
            " takes no files."
        )
        raise ModelRetry(msg)
    if answer.file_count + count > MAX_FILES:
        msg = f"A message takes {MAX_FILES} files at most."
        raise ModelRetry(msg)


def _how(found: Mapping[str, Any]) -> str:
    """How the chat shows an uploaded file."""
    return "a picture" if found.get("content_type") in PICTURES else "a download"


async def _load(path: str) -> tuple[str, Path, bytes]:
    """The name, the real path and the content of a file."""
    name = Path(path).name
    real = await asyncio.to_thread(Path(path).resolve)
    data = await asyncio.to_thread(_read, real, MAX_SHOWN)
    if len(data) > MAX_SHOWN:
        msg = f"{name} has more than 25 MB."
        raise ModelRetry(msg)
    return name, real, data


async def _upload(turn: Any, name: str, data: bytes) -> dict[str, Any]:
    """Store the file for one message. Return its reference."""
    try:
        return dict(await asyncio.to_thread(turn.channel.upload, name, data))
    except ChannelUnavailableError as err:
        log.warning("cannot upload a file: %s", log_cause(err))
        msg = "hagent did not answer. Try it again one time."
        raise ModelRetry(msg) from err
    except ChannelError as err:
        msg = f"hagent refused the file: {err}"
        raise ModelRetry(msg) from err


def mark_of(text: str, files: Sequence[tuple[str, bytes]] = ()) -> str:
    """What makes two replies the same: the text, and the names and the content of the
    files."""
    found = [[name, hashlib.sha256(data).hexdigest()] for name, data in files]
    return hashlib.sha256(json.dumps([text, found]).encode()).hexdigest()


async def reply(
    ctx: RunContext[Any],
    text: str,
    files: list[str] | None = None,
    *,
    end_turn: bool,
) -> str:
    """Send a message to the person, the room or the program that waits for your answer.
    They see only what you send with this tool. All plain text that you write is a
    working remark, and it is hidden by default.

    Args:
        text: The message, in Markdown, with all that the person needs.
        files: The absolute paths of files of this machine that the message shows, at
            most 10 files of 25 MB. The chat shows an image (PNG, JPEG, GIF, WebP) as a
            picture, and each other file as a download. Only for the operator.
        end_turn: true: this is your last message, and the turn ends. Call no other tool
            beside it. false: your work goes on. The operator gets the message now. A
            room or a program gets all messages of the turn as one text at the end.
    """
    turn = ctx.deps
    answer, text = turn.answer, text.strip()
    if not turn.reply or answer is None:
        msg = (
            "Nobody waits for an answer in this turn. When the operator must know"
            " something new, use `hagent-cli message post` in the shell. Then call"
            " `end_silently`."
        )
        raise ModelRetry(msg)
    if not text:
        msg = "The text is empty. Write the message into `text`."
        raise ModelRetry(msg)
    if files:
        _takes_files(turn, len(files))
    loaded = [await _load(path) for path in files or ()]
    mark = mark_of(text, [(name, data) for name, _, data in loaded])
    known, found, shown = answer.knows(mark), [], ""
    for name, _, data in loaded if not known else ():
        file = await _upload(turn, name, data)
        found.append(str(file["id"]))
        shown += f" It shows {name} as {_how(file)}."
    last = ctx.tool_call_id == turn.closing
    now = await answer.add(text, mark, found, last=last)
    if last:
        return f"This is your answer.{shown}"
    told = "The message is sent." if now else "Your answer starts with this text."
    if known:
        told = "You sent this message already, so it does not go out again."
    if not end_turn:
        return f"{told}{shown} Go on with the work. Do not send the same text again."
    return (
        f"{told}{shown} The turn goes on, because you called another tool too. Look at"
        " its result. When it changes nothing for the person, call `end_silently`."
    )


def without_files(message: ModelMessage) -> ModelMessage:
    """``message`` with a note in place of each file of ``attach_file``."""
    if not isinstance(message, ModelRequest) or not any(_files([message])):
        return message
    parts = [
        _without_file(p) if isinstance(p, ToolReturnPart) else p for p in message.parts
    ]
    return replace(message, parts=parts)


def _without_file(part: ToolReturnPart[Any, Any]) -> ToolReturnPart[Any, Any]:
    if not isinstance(part.content, list):
        return part
    kept = [FORGOTTEN if isinstance(c, BinaryContent) else c for c in part.content]
    return replace(part, content=kept)
