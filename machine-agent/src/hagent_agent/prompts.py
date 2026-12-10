"""The user prompt of each inbox item.

A prompt starts with a line that the agent writes. Text of the operator
follows as plain text. Data of other sources goes into a data frame: JSON
with no ``<``, so no text in it can close the frame.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from hagent_machine import Item

# The text that ends such a turn goes to the chat, so the model must know how to
# end a turn without one. It stands in the prompt, because the agent can change
# its file of instructions.
NOBODY_WAITS = (
    "[Nobody waits for an answer to this item. Do the work that it needs. When"
    " the operator must know something, end with a text: the chat shows it."
    " Else end with the tool `end_silently`.]"
)

# The item names only the parts of the request. An approval can change more, for
# example the list of the services, and no other item tells the agent.
NEW_SCOPE = (
    "[The new Home Assistant scope applies now. `GET /self/scope` on the channel"
    " gives the whole scope.]"
)


def frame(source: str, data: Any) -> str:
    text = json.dumps(data, ensure_ascii=False, indent=1).replace("<", "\\u003c")
    return f'<data source="{source}">\n{text}\n</data>'


def _head(item: Item, now: datetime) -> str:
    lines = [
        f"[inbox item {item.id}; kind: {item.kind}; cause: {item.cause};"
        f" made: {item.created_at}; now: {now:%Y-%m-%dT%H:%M:%SZ}]"
    ]
    if item.attempt > 1:
        lines.append(
            f"[attempt {item.attempt}: an earlier attempt of this item stopped"
            " before its end. Check what it already did before you repeat an"
            " action.]"
        )
    return "\n".join(lines)


def _message(item: Item) -> list[str]:
    data = item.data
    parts = []
    if reply := data.get("in_reply_to"):
        parts.append("The operator replies to this message:\n" + frame("chat", reply))
    if options := data.get("options"):
        parts.append("Message options: " + json.dumps(options, ensure_ascii=False))
    if files := data.get("attachments"):
        keys = ("id", "name", "size", "content_type")
        refs = [
            {
                **{k: f.get(k) for k in keys},
                "path": f"/inbox/{item.id}/files/{f.get('id')}",
            }
            for f in files
        ]
        parts.append(
            "Attached files. Get the content with GET <path> on the channel:\n"
            + frame("attachments", refs)
        )
    return [*parts, str(data.get("text") or "")]


def _answer(item: Item, question: Mapping[str, Any] | None) -> list[str]:
    """The history does not always hold the question: code of the agent can
    ask it, and the history bound can drop it."""
    data = item.data
    asked: dict[str, Any] = {"cause_text": item.cause_text}
    if question is not None:
        asked |= {k: question.get(k) for k in ("title", "text")}
        choices = question.get("choices") or ()
        asked["choices"] = [c.get("label") for c in choices]
    choice = data.get("choice")
    label = choice.get("label") if isinstance(choice, Mapping) else choice
    parts = [
        "Your question:\n" + frame("question", asked),
        f"The operator answers your question {data.get('message_id')}: {label}",
    ]
    if text := data.get("text"):
        parts.append(str(text))
    return parts


def _invocation(item: Item) -> list[str]:
    data = item.data
    parts = [str(data.get("text") or "Do the task that the data describes.")]
    if extra := data.get("data"):
        parts.append(frame("invocation", extra))
    return parts


def _other(item: Item) -> list[str]:
    data = dict(item.data)
    # The operator writes the note of a decision, so it is not only data.
    note = data.pop("note", None) if item.kind == "request_decision" else None
    parts = [NOBODY_WAITS, frame(item.kind, {"cause_text": item.cause_text, **data})]
    if item.kind == "request_decision" and data.get("version") is not None:
        parts.append(NEW_SCOPE)
    if note:
        parts.append(f"The operator writes about this decision:\n{note}")
    return parts


def prompt(
    item: Item,
    now: datetime | None = None,
    *,
    question: Mapping[str, Any] | None = None,
) -> str:
    """The user prompt of ``item``. ``question`` is the message that an
    ``answer`` item answers."""
    parts = [_head(item, now or datetime.now(UTC))]
    match item.kind:
        case "message":
            parts += _message(item)
        case "answer":
            parts += _answer(item, question)
        case "invocation":
            parts += _invocation(item)
        case _:
            parts += _other(item)
    return "\n\n".join(p for p in parts if p)
