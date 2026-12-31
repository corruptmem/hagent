"""The true ``last_reported`` of the states for the app (revision 28, TASK-303, see
docs/link.md, "The true last_reported").

HA makes the JSON text of a state one time, and a report with the same value only
changes the time in the ``State`` object. So ``get_states`` gives the app an old time.
This module reads the objects.
"""

from __future__ import annotations

import time
from asyncio import sleep
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from .const import LAST_REPORTED_RESULT
from .values import number

# The states that one step reads. HA does its other work between two steps.
STATES_PER_STEP = 500
# The most rows of one message: about 80 KB with entity IDs of 40 characters, and
# 300 KB with the longest ones.
ROWS_PER_MESSAGE = 1000


async def answer_last_reported(
    hass: HomeAssistant,
    msg: Mapping[str, Any],
    send: Callable[[dict[str, Any]], Awaitable[None]],
) -> None:
    """Send the times of the entities that reported the same value again at or after
    ``since``. Without ``since``, send the times of all such entities."""
    # A report after this time is for the next question.
    started = time.time()
    since = number(msg.get("since"))
    if since is None or since > started:
        # Also after HA set its clock back.
        since = 0
    part = {"type": LAST_REPORTED_RESULT, "id": msg["id"], "started": started}
    rows: list[list[Any]] = []
    states = hass.states.async_all()
    for at in range(0, len(states), STATES_PER_STEP):
        rows += [
            [state.entity_id, state.last_updated_timestamp, reported]
            for state in states[at : at + STATES_PER_STEP]
            if (reported := state.last_reported_timestamp) >= since
            and reported != state.last_updated_timestamp
        ]
        if len(rows) >= ROWS_PER_MESSAGE:
            await send({**part, "rows": rows[:ROWS_PER_MESSAGE], "done": False})
            del rows[:ROWS_PER_MESSAGE]
        await sleep(0)
    await send({**part, "rows": rows, "done": True})
