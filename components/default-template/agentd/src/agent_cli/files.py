"""The tool ``attach_file``: the model looks at an image or a PDF.

The shell gives only text. A file stays in the history until its turn ends, and
then the history keeps only its name. hagent reserves the budget of a model call
by the size of the request, so a file that stays could stop each later turn. A
model that sees no images also gets no old ones.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from pydantic_ai import BinaryContent, ModelRetry, RunContext
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart

# Anthropic takes an image of 5 MB after base64, which adds a third.
MAX_FILE = 3_500_000
MAX_TURN = 10_000_000
FORGOTTEN = (
    "[You saw this file in an earlier turn. The chat does not keep files. To see it"
    " again, attach it again.]"
)
SMALLER = (
    " Make it smaller first, for example with Pillow: `uv run --with pillow python`."
)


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


def _read(path: Path) -> bytes:
    try:
        if not path.is_file():
            msg = f"There is no file {path}."
            raise ModelRetry(msg)
        with path.open("rb") as file:
            return file.read(MAX_FILE + 1)
    except OSError as err:
        msg = f"Cannot read {path}: {err.strerror}."
        raise ModelRetry(msg) from err


async def attach_file(ctx: RunContext[Any], path: str) -> list[str | BinaryContent]:
    """Look at an image (PNG, JPEG, GIF, WebP) or a PDF of this machine. You see
    the file until this turn ends. This tool cannot open a text file: read that
    in the shell.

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
