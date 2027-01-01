"""How the agent tells its answer from a **remark**, a text that is only about its work.

There are three ways, and this module selects one for each model:

- ``label``: the API labels each text (``phase`` of the OpenAI Responses API). A text
  with no label follows the rule.
- ``tool``: the model sends each message with the tool ``reply``. Each plain text is a
  remark.
- ``rule``: a text before a tool call is a remark, and the last text is the answer.

The tools (``tools``) and the instructions (``instructions_of``) follow the way.
``docs/design-machine.md`` tells which models were compared.
"""

from __future__ import annotations

import re
from typing import Literal

type Way = Literal["label", "tool", "rule"]

# The name of the tool. ``answer`` reads its arguments while they arrive.
REPLY = "reply"
# The models that do better with the tool than with the rule. Add a model only after a
# comparison.
TOOL_MODELS: tuple[re.Pattern[str], ...] = (
    re.compile(r"openrouter/meta/muse-ember-1\.1"),
)


def way_of(key: str) -> Way:
    """The way of the model ``key``."""
    if any(form.fullmatch(key) for form in TOOL_MODELS):
        return "tool"
    # Only this API has labels. An older model gives none, and the rule applies.
    return "label" if key.startswith("openai/") else "rule"


_TEXT = """# How you answer

Your last text of a turn is the answer. In the chat, a text before a tool call is a
**remark**: the chat shows it small while you work, and folds it away after the turn.

- Write a remark only when it says something new, in one short sentence. Do not repeat
  the comment of the command or an earlier remark. Most calls need none.
- Put all that the person needs into the answer, also what a remark said already.
- `show_file` shows a file to the operator, in the answer that they wait for. An image
  (PNG, JPEG, GIF or WebP) shows as a picture, and each other file as a download. Then
  write the text of the answer, and do not post the file a second time."""

_TOOL = """# How you answer

**All plain text that you write is a working remark. It is hidden by default. The
person sees only what you send with the tool `reply`.** This is so in the chat, in a
room and for a program that waits for your answer.

- Each answer needs a call of `reply`. Put all that the person needs into its `text`.
- `end_turn: true` sends the answer and ends the turn. Use it for the last message. Do
  your work first: call no other tool beside it.
- `end_turn: false` sends a message while your work goes on. Use it only when the person
  must know something before the end. Do not send the same thing again at the end. Only
  the operator gets it at once, in the chat. A room or a program gets all messages of
  the turn as one text at the end.
- `files` shows files of this machine with the text, only to the operator: an image
  (PNG, JPEG, GIF or WebP) as a picture, and each other file as a download. The result
  of the tool tells which.
- A remark is one short sentence about your work, and only when it says something new.
  Most calls need none.
- In a turn that nobody waits for, `reply` does not work. Write to the operator with
  `hagent-cli message post`."""


def instructions_of(way: Way) -> str:
    """The part of the instructions about the answer. Only the way ``tool`` says that a
    plain text is hidden."""
    return _TOOL if way == "tool" else _TEXT
