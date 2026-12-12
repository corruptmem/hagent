"""The turn rows of the harness interface (TASK-71, TASK-243).

A **turn row** is an invocation row that a harness writes for one turn of
its own work, not for an invocation of the router. The code harness writes
one turn row for each conversation turn (``code/turn_rows.py``). The
surface reads the turn rows, but it never runs them:

- the router recovery skips them (``router/store.py``);
- the chat, the link and the pipeline history do not show them as results
  of an invocation;
- the inspect views and the pins find the turn of a row by its ID.

This module holds the one definition of the turn row format. The surface
and the harnesses read it from here. An SQL statement takes the pattern
``TURN_SOURCE_LIKE`` as a parameter, not as text. The module has no app
imports, so each part of the app can import it without an import cycle.
"""

from __future__ import annotations

import re

# The source of a turn row starts with this prefix. The wake reasons of the
# turn follow it, joined with ``+`` (for example ``wake:chat+schedule``).
TURN_SOURCE_PREFIX = "wake:"
# The SQL ``LIKE`` pattern of the source of a turn row. The prefix has no
# ``%`` or ``_``, so the pattern needs no escape.
TURN_SOURCE_LIKE = TURN_SOURCE_PREFIX + "%"
# The source key of a turn row.
TURN_SOURCE_KEY = "wake"
# The path of a turn row. A chat invocation that a turn answered has the
# same path.
CONVERSATION_PATH = "conversation"
# The ID of a turn row: ``code-<agent ID>-<turn ID>``. The turn ID has at
# most 18 digits.
TURN_ID_PATTERN = r"code-[a-f0-9]{32}-[0-9]{1,18}"
_TURN_ID = re.compile(r"code-([a-f0-9]{32})-([0-9]{1,18})")


def turn_invocation_id(agent_id: str, turn_id: int) -> str:
    """The ID of the turn row of the turn ``turn_id`` of the agent."""
    return f"code-{agent_id}-{turn_id}"


def turn_of(agent_id: str, invocation_id: str | None) -> int | None:
    """The turn ID in the ID of a turn row of the agent, or ``None``."""
    if invocation_id is None:
        return None
    prefix = turn_invocation_id(agent_id, 0)[:-1]
    if not invocation_id.startswith(prefix):
        return None
    tail = invocation_id.removeprefix(prefix)
    return int(tail) if tail.isdigit() else None


def parse_turn_id(invocation_id: str) -> tuple[str, int] | None:
    """The agent ID and the turn ID of the ID of a turn row, or ``None``."""
    match = _TURN_ID.fullmatch(invocation_id)
    if match is None:
        return None
    return match.group(1), int(match.group(2))


def is_turn_source(source: object) -> bool:
    """True if ``source`` is the source of a turn row."""
    return isinstance(source, str) and source.startswith(TURN_SOURCE_PREFIX)


def turn_reasons(source: str) -> str:
    """The source without the turn prefix: the wake reasons of a turn row
    (for example ``chat+schedule``), or the source of another row."""
    return source.removeprefix(TURN_SOURCE_PREFIX)
