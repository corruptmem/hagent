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


def _answer(item: Item) -> list[str]:
    data = item.data
    choice = data.get("choice")
    label = choice.get("label") if isinstance(choice, Mapping) else choice
    parts = [f"The operator answers your question {data.get('message_id')}: {label}"]
    if text := data.get("text"):
        parts.append(str(text))
    return parts


def _invocation(item: Item) -> list[str]:
    data = item.data
    parts = [str(data.get("text") or "Do the task that the data describes.")]
    if extra := data.get("data"):
        parts.append(frame("invocation", extra))
    return parts


def prompt(item: Item, now: datetime | None = None) -> str:
    """The user prompt of ``item``."""
    parts = [_head(item, now or datetime.now(UTC))]
    match item.kind:
        case "message":
            parts += _message(item)
        case "answer":
            parts += _answer(item)
        case "invocation":
            parts += _invocation(item)
        case _:
            parts.append(frame(item.kind, {"cause_text": item.cause_text, **item.data}))
    return "\n\n".join(p for p in parts if p)
