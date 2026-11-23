"""The author of a pipeline change (task-51.1).

``change_author`` carries the author from the caller to the rule store:
``agent`` (the agent itself, set by the tool executor for the ``self``
tools), ``agent:<ID>`` (another agent, set by the ``manage`` writer),
``user`` (the rule routes) and ``app`` (the default: any other caller).
Read it before ``Database.run``: the worker thread does not see context
variables. The module imports nothing from the app, so every package can
use it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

change_author: ContextVar[str] = ContextVar("pipeline_change_author", default="app")


@contextmanager
def authored(author: str) -> Iterator[None]:
    """Set ``change_author`` for the block."""
    token = change_author.set(author)
    try:
        yield
    finally:
        change_author.reset(token)
