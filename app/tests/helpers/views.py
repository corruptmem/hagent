"""The inspect views of the built-in harnesses, as the app binds them
(``harness/views.py``, TASK-243)."""

from __future__ import annotations

from hagent_app.code.inspect_view import CodeTraceView
from hagent_app.machine.inspect_view import MachineTraceView

TRACE_VIEWS = (CodeTraceView(), MachineTraceView())
