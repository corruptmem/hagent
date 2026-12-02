"""The state of each managed output for the Outputs tab (TASK-111).

Terms:

- **Mode**: ``live`` or ``shadow`` (design-code-first 16). An agent that is
  not a code agent is always live. The state of an output looks at the
  writes of the current mode of the agent only.
- **Required output** and **staleness duration**: see ``staleness``
  (TASK-126). ``required`` maps each required key to its duration in
  seconds. An agent that is not a code agent has no required outputs.
- **Current write**: the newest write of the output in the mode of the
  agent: the newest live write for a live agent, the newest shadow write
  for a shadow agent. A shadow agent never shows a live write, and a live
  agent never shows a shadow write (TASK-125).
- **Empty value**: ``null`` (HA shows unknown) or the empty text ``""``.
  ``0`` and ``false`` are values.
- **Freshness**: one of these states, in this order of check:

  1. ``missing``: the output has no write in the current mode.
  2. ``unavailable``: HA does not show a value. The current value is
     empty, the integration link is down, or the link leaves out the
     outputs of the agent for their size. The link checks apply to a live
     agent only.
  3. ``None`` (no state): the output is optional. Many writers write
     only on a change, so the age of the value tells nothing about the
     agent. The tab shows the age instead (``changed_at``).
  4. ``stale``: the output is required, and its current write is older
     than its staleness duration. A live confirmation counts as a write.
     After a mode change, the count starts at the change (``staleness``).
  5. ``fresh``: none of the above.

"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Literal

from hagent_app.outputs import history
from hagent_app.outputs.staleness import is_stale, latest, mode_since
from hagent_app.outputs.store import OutputRow

type Freshness = Literal["fresh", "stale", "missing", "unavailable"] | None
# Why HA cannot show the value of a live output: the link is down, or the
# link leaves out the outputs of the agent (``outputs_withheld``).
type LinkState = Literal["link_down", "withheld"] | None


def freshness(  # noqa: PLR0913 - the parts of one state
    last: history.Write | None,
    *,
    stale_after: int | None,
    now: datetime,
    link: LinkState,
    shadow: bool,
    switched: str | None = None,
) -> Freshness:
    """The freshness of one output. ``stale_after`` is the staleness
    duration of a required output, or ``None`` for an optional output.
    ``switched`` is the time of the last mode change, or ``None``."""
    if last is None:
        return "missing"
    if is_empty(last.value) or (not shadow and link is not None):
        return "unavailable"
    if stale_after is None:
        return None
    since = latest(last.written_at, switched) or last.written_at
    return "stale" if is_stale(since, stale_after, now) else "fresh"


def is_empty(value: Any) -> bool:
    """True for a value that HA shows as no value: ``null`` or ``""``."""
    return value is None or value == ""


def overview(  # noqa: PLR0913 - the parts of one state
    conn: sqlite3.Connection,
    agent_id: str,
    rows: Sequence[OutputRow],
    *,
    required: Mapping[str, int],
    shadow: bool,
    link: LinkState,
    now: datetime,
) -> list[dict[str, Any]]:
    """The state of each output: the latest live and shadow write, the
    current write, the time of its value and the freshness. Each output
    costs at most three indexed reads, so the cost does not grow past the
    bound of the history."""
    items: list[dict[str, Any]] = []
    switched = mode_since(conn, agent_id, shadow=shadow) if required else None
    for row in rows:
        live = history.latest(conn, agent_id, row.key, shadow=False)
        if live is None and row.value_at is not None:
            # A value from before the write history (TASK-111): the output
            # row holds the last write, with no invocation.
            live = history.Write(
                0,
                agent_id,
                row.key,
                None,
                row.last_confirmed or row.value_at,
                row.value,
                shadow=False,
                changed=True,
            )
        would = history.latest(conn, agent_id, row.key, shadow=True)
        stale_after = required.get(row.key)
        last = would if shadow else live
        changed_at = (
            None
            if last is None
            else history.unchanged_since(conn, agent_id, row.key, last)
            if shadow
            else row.value_at or last.written_at
        )
        items.append(
            {
                **row.public(),
                "required": stale_after is not None,
                "stale_after_seconds": stale_after,
                "last_live": None if live is None else live.public(),
                "last_shadow": None if would is None else would.public(),
                "mode": "shadow" if shadow else "live",
                "last": None if last is None else last.public(),
                "changed_at": changed_at,
                "freshness": freshness(
                    last,
                    stale_after=stale_after,
                    now=now,
                    link=link,
                    shadow=shadow,
                    switched=switched,
                ),
            }
        )
    return items
