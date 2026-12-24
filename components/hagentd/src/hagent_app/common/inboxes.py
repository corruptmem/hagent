"""The names of the inboxes of an agent (design-machine section 5.7.6).

An inbox is only a name on an item. The router, the scheduler, the link and
the machine harness use this rule, so it is not in one of them.
"""

from __future__ import annotations

import re
from typing import Any

# The inbox of an item and of a read with no name.
DEFAULT_INBOX = "default"
# The field of an operator message that names the question that it closes.
ANSWERS = "answers_question"
_INBOX = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
INBOX_RULE = (
    "an inbox name has 1 to 64 characters of a-z, 0-9, _ and -, and it starts"
    " with a letter or a digit"
)


def checked_inbox(value: Any) -> str:
    """The checked name of an inbox; ``None`` gives ``default``. Raise
    ``ValueError`` with the rule."""
    if value is None:
        return DEFAULT_INBOX
    if not isinstance(value, str) or not _INBOX.fullmatch(value):
        raise ValueError(INBOX_RULE)
    return value


__all__ = ["ANSWERS", "DEFAULT_INBOX", "INBOX_RULE", "checked_inbox"]
