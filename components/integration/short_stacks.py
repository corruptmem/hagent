"""A pytest plugin that makes the debug mode of asyncio cheaper. Load it with
``python -m pytest -p short_stacks``.

The HA test plugin turns on the debug mode for each test. In that mode, asyncio
records the stack that made each future and task, up to the root of the stack,
with the source lines. This took 46 % of the CPU time of the tests. With this
plugin, asyncio records the two innermost frames: the "created at" place of its
messages. The debug mode and its checks stay on.

The C module ``_asyncio`` reads ``traceback.extract_stack`` one time, at its
import. So the plugin gives it the short function for that import only, and
``traceback`` is as before for all other code."""

from __future__ import annotations

import sys
import traceback
from types import FrameType

# ``create_task`` removes its own frame, so one more than the place.
FRAMES = 2

if "_asyncio" in sys.modules:
    message = "short_stacks must load before asyncio: use python -m pytest -p"
    raise ImportError(message)

_extract = traceback.extract_stack


def _short(
    f: FrameType | None = None, limit: int | None = None
) -> traceback.StackSummary:
    return _extract(f or sys._getframe(1), limit=limit or FRAMES)


traceback.extract_stack = _short
try:
    from asyncio import constants
finally:
    traceback.extract_stack = _extract

# The handles and the coroutines of the debug mode have their own limit.
constants.DEBUG_STACK_DEPTH = FRAMES
