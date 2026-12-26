"""The conversation key of an invocation."""

from __future__ import annotations


def conversation_key(source: str, conversation_id: str | None) -> str:
    """The value of ``turns.source_key``: a label for the Inspect screens.

    The history does not group turns by it (design section 13.1). The
    router uses the same form for ``last_result`` and for the queue of the
    conversation. A chat conversation of the management UI has the prefix
    ``chat:``, the messages of connected programs have ``outside:``, and every
    other conversation (Assist) has ``assist:``.
    """
    if not conversation_id:
        return source
    prefix = source if source in {"chat", "outside"} else "assist"
    return f"{prefix}:{conversation_id}"
