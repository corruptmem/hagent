"""The ``output`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

import builtins
from typing import Any

from hagent import _models
from hagent._call import UNSET, Unset, call

__all__ = [
    "set",
]


def set(
    *,
    values: builtins.dict[str, Any],
    attributes: builtins.dict[str, Any] | Unset | None = UNSET,
) -> Any:
    """Set the values of your managed outputs: values maps each output key to its value.
    A binary_sensor takes true or false, an enum sensor one of its options, a sensor
    with a unit, state_class or numeric device_class a number, and another sensor a text
    of at most 255 characters. null sets the state unknown. Optional attributes maps an
    output key of values to an object of state attributes (names a-z, 0-9 and _; each
    value any JSON value, lists and objects too; at most 14336 bytes as JSON); HA shows
    them on the entity. They are part of the value: a write without them clears them.
    Send the same value and attributes again to confirm it; a confirmation does not
    count against the limit of changed values in 60 s (guardrails.max_output_changes,
    default 120). Declare outputs in [outputs] of agent.toml. Each output is required:
    write or confirm it within its staleness duration (stale_after_seconds of the output
    or of [freshness], default 300), or the next turn gets a stale-outputs error. To
    keep a value, send it again unchanged, with the same attributes. required = false
    makes an output optional. The outputs of a result set no attributes, so they clear
    the attributes of a key.
    """
    return call("output.set", _models.OutputSet, locals())
