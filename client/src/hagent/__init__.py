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
for the result. The app runs the scope check, the budget and the audit log.
An error of the app raises ``ToolError`` with its code. A call works only
while an invocation runs (``no_invocation``). The app has no approvals
(TASK-159): the scope of the agent decides each call. The functions are
synchronous.

``hagent.radio_stream`` reads the live radio streams of a machine (TASK-254.4).

``hagent.self`` holds the pin tools (TASK-158): ``hagent.self.pin`` posts a
chat message for the operator and pins it.

``Invocation`` and ``Result`` are the types of the entry function
(design-code-first 9.1). ``Invocation`` is a discriminated union on
``kind``. With ``invocation = "typed"`` in ``agent.toml``, the entry function
gets the typed value. Without it, it gets the plain JSON object, and
``parse_invocation`` gives the typed value.
"""

from hagent import (
    files,
    ha,
    knowledge,
    llm,
    operator,
    output,
    peer,
    radio,
    radio_stream,
    self,
)
from hagent._call import ToolError
from hagent.types import (
    CallInvocation,
    EventInvocation,
    InputInvocation,
    InputRef,
    Invocation,
    OperatorInvocation,
    PeerInvocation,
    Result,
    ScheduleInvocation,
    TestInvocation,
    TriggerRef,
    parse_invocation,
)

__all__ = [
    "CallInvocation",
    "EventInvocation",
    "InputInvocation",
    "InputRef",
    "Invocation",
    "OperatorInvocation",
    "PeerInvocation",
    "Result",
    "ScheduleInvocation",
    "TestInvocation",
    "ToolError",
    "TriggerRef",
    "files",
    "ha",
    "knowledge",
    "llm",
    "operator",
    "output",
    "parse_invocation",
    "peer",
    "radio",
    "radio_stream",
    "self",
]
