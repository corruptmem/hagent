"""What the agent writes into the journal about an error.

The operator and hagent read the journal, and other programs keep it. The text of an
error can have a part of a prompt or of an answer: a provider repeats its input there.
So a line has only the class of the error, its status and its code, and a traceback has
only the places in the code. The folder of the turn has the text.
"""

from __future__ import annotations

import copy
import logging
import re
import traceback
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import Any

# A code is one word. A text is not.
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,40}")


def log_cause(err: BaseException) -> str:
    """The class of ``err``, its status and its code, and the same of its cause."""
    cause = f" (from {_words(err.__cause__)})" if err.__cause__ is not None else ""
    return f"{_words(err)}{cause}"


def _words(err: BaseException) -> str:
    words = [type(err).__name__]
    status = getattr(err, "status", None) or getattr(err, "status_code", None)
    if isinstance(status, int):
        words.append(str(status))
    if isinstance(err, OSError) and err.errno is not None:
        # The words of the system, or of this program. The name of the file stays out.
        words.append(str(err.strerror))
    words += [c for c in _codes(err) if isinstance(c, str) and _CODE.fullmatch(c)][:1]
    return " ".join(words)


def _codes(err: BaseException) -> list[Any]:
    body = getattr(err, "body", None)
    error = body.get("error", body) if isinstance(body, Mapping) else None
    found = [getattr(err, "code", None)]
    if isinstance(error, Mapping):
        found += [error.get("code"), error.get("type")]
    return found


def places_of(err: BaseException) -> str:
    """The traceback of ``err`` with no text of an error and no line of code. It has the
    places in this program, and the last one."""
    lines = []
    for one in _chain(err):
        lines.append(_words(one))
        frames = traceback.extract_tb(one.__traceback__)
        for frame in frames:
            path = Path(frame.filename)
            if path.parent.name == __package__ or frame is frames[-1]:
                name = f"{path.parent.name}/{path.name}"
                lines.append(f"  {name}:{frame.lineno} in {frame.name}")
    return "\n".join(lines)


def _chain(err: BaseException) -> list[BaseException]:
    """``err``, the ones in its group, and their causes."""
    found: list[BaseException] = []
    todo: list[BaseException | None] = [err]
    while todo:
        one = todo.pop(0)
        if one is None or any(one is f for f in found):
            continue
        found.append(one)
        if isinstance(one, BaseExceptionGroup):
            todo += one.exceptions
        todo += [one.__cause__, None if one.__suppress_context__ else one.__context__]
    return found


class SafeFormatter(logging.Formatter):
    """Keeps the text of each error out of a traceback, also of a library."""

    def format(self, record: logging.LogRecord) -> str:
        # Another handler can have left its own traceback in the record.
        clean = copy.copy(record)
        clean.exc_text = None
        return super().format(clean)

    def formatException(  # noqa: N802 - the name of ``logging``
        self,
        ei: tuple[type[BaseException], BaseException, TracebackType | None]
        | tuple[None, None, None],
    ) -> str:
        return "" if ei[1] is None else places_of(ei[1])


class JournalFormatter(SafeFormatter):
    """Puts the level of the journal before each line (``<3>`` is an error).
    Without it, systemd gives each line of the output the level "info", and
    the log panel of hagent cannot find the errors. systemd
    takes the prefix out of the text."""

    def format(self, record: logging.LogRecord) -> str:
        if record.levelno >= logging.ERROR:
            level = 3
        elif record.levelno >= logging.WARNING:
            level = 4
        else:
            level = 6 if record.levelno >= logging.INFO else 7
        # A traceback has more than one line. Each line is an entry.
        lines = super().format(record).split("\n")
        return "\n".join(f"<{level}>{line}" for line in lines)
