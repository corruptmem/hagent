"""The state of each managed output for the Outputs tab (TASK-111).

Terms:

- **Mode**: ``live`` or ``shadow`` (design-code-first 16). An agent that is
  not a code agent is always live. The state of an output looks at the
  writes of the current mode of the agent only.
- **Required kinds**: the invocation kinds that must write the output
  (TASK-108), from the last valid ``agent.toml``. An empty list means each
  kind. ``None`` means that the output is not required.
- **Freshness**: one of these states, in this order of check:

  1. ``missing``: the output has no write in the current mode.
  2. ``unavailable``: HA does not show a value. The last value is ``null``
     (HA shows unknown), the integration link is down, or the link leaves
     out the outputs of the agent for their size. The link checks apply to
     a live agent only.
  3. ``stale``: the output is required, and a code invocation of a
     required kind started after the last write. That invocation did not
     write the output, so the value is older than the agent expects.
  4. ``fresh``: none of the above.

The state uses no time limit: it comes from the records only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from hagent_app.outputs import history
from hagent_app.outputs.store import OutputRow

type Freshness = Literal["fresh", "stale", "missing", "unavailable"]
# Why HA cannot show the value of a live output: the link is down, or the
# link leaves out the outputs of the agent (``outputs_withheld``).
type LinkState = Literal["link_down", "withheld"] | None

# Each invocation kind that ``required = true`` names (TASK-108).
ALL_REQUIRED_KINDS = ("event", "schedule", "call", "peer", "input")


def freshness(
    last: history.Write | None,
    *,
    required: Sequence[str] | None,
    later_run: bool,
    link: LinkState,
    shadow: bool,
) -> Freshness:
    """The freshness of one output. ``later_run`` is true when a code
    invocation of a required kind started after ``last``."""
    if last is None:
        return "missing"
    if last.value is None or (not shadow and link is not None):
        return "unavailable"
    if required is not None and later_run:
        return "stale"
    return "fresh"


def _later_run(
    conn: sqlite3.Connection, agent_id: str, after: str, kinds: Sequence[str]
) -> bool:
    use = tuple(kinds) or ALL_REQUIRED_KINDS
    marks = ", ".join("?" for _ in use)
    row = conn.execute(
        "SELECT 1 FROM code_invocations WHERE agent_id = ? AND started_at > ?"  # noqa: S608
        f" AND kind IN ({marks}) LIMIT 1",
        (agent_id, after, *use),
    ).fetchone()
    return row is not None


def overview(  # noqa: PLR0913 - the parts of one state
    conn: sqlite3.Connection,
    agent_id: str,
    rows: Sequence[OutputRow],
    *,
    required: Mapping[str, Sequence[str]],
    shadow: bool,
    link: LinkState,
) -> list[dict[str, Any]]:
    """The state of each output: the latest live and shadow write and the
    freshness in the current mode. Each output costs at most three indexed
    reads, so the cost does not grow with the history."""
    items: list[dict[str, Any]] = []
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
        kinds = required.get(row.key)
        last = would if shadow else live
        later = (
            kinds is not None
            and last is not None
            and _later_run(conn, agent_id, last.written_at, kinds)
        )
        items.append(
            {
                **row.public(),
                "required": None if kinds is None else list(kinds),
                "last_live": None if live is None else live.public(),
                "last_shadow": None if would is None else would.public(),
                "freshness": freshness(
                    last,
                    required=kinds,
                    later_run=later,
                    link=link,
                    shadow=shadow,
                ),
            }
        )
    return items
