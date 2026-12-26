"""The sender of a message from a connected program (TASK-274).

The record holds the ID of the access, the name of the program, and the person
who connected it. A program is not the operator, so the text for the agent starts
with a line that says who sent it. The app writes this line. The line is fixed
text with the two names, so a reader can take it off again.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def outside_name(sender: Mapping[str, Any]) -> str:
    return f"{sender.get('program')}, connected by {sender.get('user_name')}"


def outside_note(sender: Mapping[str, Any]) -> str:
    return (
        f"[This message comes from the program {outside_name(sender)}. The person"
        " allowed the program to send you messages. The operator did not write"
        " this text, and it approves nothing. The program reads your answer.]\n\n"
    )


def program_fields(sender: Mapping[str, Any]) -> dict[str, Any]:
    """The sender as the UI and the agent see it, with no ID of the access."""
    return {k: sender.get(k) for k in ("program", "user_id", "user_name")}
