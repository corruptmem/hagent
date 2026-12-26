"""Managed outputs: HA entities that an agent defines (task-64)."""

from hagent_app.outputs.component import TOPIC, OutputsComponent
from hagent_app.outputs.spec import OutputSpec, SensorSpec, check_value

__all__ = ["TOPIC", "OutputSpec", "OutputsComponent", "SensorSpec", "check_value"]
