"""The ``output`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

import builtins
from typing import Any

from hagent import _models
from hagent._call import call

__all__ = [
    "set",
]


def set(
    *,
    values: builtins.dict[str, Any],
) -> Any:
    """Set the values of your managed outputs: values maps each output key to its value.
    A binary_sensor takes true or false, an enum sensor one of its options, a sensor
    with a unit, state_class or numeric device_class a number, and another sensor a text
    of at most 255 characters. null sets the state unknown. Send an unchanged value to
    confirm it; a confirmation does not count against the limit of 120 changed values in
    60 s. Declare outputs in [outputs] of agent.toml. Each output is required: write or
    confirm it within its staleness duration (stale_after_seconds of the output or of
    [freshness], default 300), or the next turn gets a stale-outputs error. To keep a
    value, send it again unchanged. required = false makes an output optional.
    """
    return call("output.set", _models.OutputSet, locals())
