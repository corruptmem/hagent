"""The client library of hagent code agents (design-code-first 10.3).

The code of a code agent calls its tools with the functions of the tool
modules::

    from hagent import ha, llm

    state = ha.get_state(entity_id="sensor.room_a_temperature")
    answer = llm.decide(
        values={"temperature": 18},
        questions=[{"type": "yes_no", "name": "cold", "text": "Is it cold?"}],
    )

Each function validates its arguments, sends the call to the app and waits
for the result. The app runs the scope check, the approval check, the budget
and the audit log. An error of the app raises ``ToolError`` with its code.
A call works only while an invocation runs (``no_invocation``). A call that
needs approval fails with ``approval_required``. The functions are
synchronous.

``Invocation`` and ``Result`` are the types of the entry function
(design-code-first 9.1). The entry function gets the invocation as a plain
JSON object; ``Invocation.model_validate`` gives the typed value.
"""

from hagent import files, ha, knowledge, llm, output, peer
from hagent._call import ToolError
from hagent.types import Invocation, Result

__all__ = [
    "Invocation",
    "Result",
    "ToolError",
    "files",
    "ha",
    "knowledge",
    "llm",
    "output",
    "peer",
]
