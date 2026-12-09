"""History helpers that the harnesses share: the conversation key and the
text of an update entry."""

from __future__ import annotations

from collections.abc import Sequence


def conversation_key(source: str, conversation_id: str | None) -> str:
    """The value of ``turns.source_key``: a label for the Inspect screens.

    The history does not group turns by it (design section 13.1). The
    router uses the same form for ``last_result`` and for the queue of the
    conversation. A chat conversation of the management UI has the prefix
    ``chat:``; every other conversation (Assist) has ``assist:``.
    """
    if not conversation_id:
        return source
    prefix = "chat" if source == "chat" else "assist"
    return f"{prefix}:{conversation_id}"


def update_entry(lines: Sequence[str], at: str) -> str:
    """The text of one update entry."""
    return "\n".join([f"### Update | {at}", *lines])
