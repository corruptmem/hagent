"""The retired ``output_file`` argument of the data tools.

The analysis workspace of the app went with the old harnesses (TASK-255.4),
so no tool can write its result to a file. The argument stays in the
schemas: the client library keeps its function signatures, and old code
gets the clear error ``output_file_retired``. Each tool refuses it in
``authorize``, before it reads data.
"""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator, Field

from hagent_app.tools.scope import ScopeDeniedError

MAX_DEPTH = 8
_PATH_CHARS = re.compile(r"[A-Za-z0-9_\-./ ]{1,255}")


def check_path(value: str) -> str:
    """Check an output path as text. Return it, or raise ``ValueError``."""
    if value.startswith("/"):
        msg = "a workspace path must be relative, not absolute"
        raise ValueError(msg)
    if not _PATH_CHARS.fullmatch(value):
        msg = "a workspace path uses letters, digits, '_', '-', '.', ' ' and '/' only"
        raise ValueError(msg)
    parts = value.split("/")
    if any(part.strip() in {"", ".", ".."} for part in parts):
        msg = "a workspace path must not have empty, '.' or '..' parts"
        raise ValueError(msg)
    if len(parts) > MAX_DEPTH:
        msg = f"a workspace path has at most {MAX_DEPTH} parts"
        raise ValueError(msg)
    return value


WorkspacePath = Annotated[str, Field(max_length=255), AfterValidator(check_path)]
# The text is in the generated client library. A change of it changes the
# library.
OUTPUT_FILE_HELP = (
    "Optional workspace path (for example 'data/kitchen.csv'). With it, the "
    "tool writes its full result to that file and returns only a summary. "
    "The extension selects the format: .csv or .json."
)
OUTPUT_FILE_RETIRED = "output_file_retired"
OUTPUT_FILE_RETIRED_MESSAGE = (
    "the app has no analysis workspace, so output_file is not available; "
    "call the tool without output_file and write the result to a file of "
    "the agent"
)


def refuse_output_file(path: str | None) -> None:
    """Deny a call with ``output_file``."""
    if path is not None:
        raise ScopeDeniedError(OUTPUT_FILE_RETIRED, OUTPUT_FILE_RETIRED_MESSAGE)
