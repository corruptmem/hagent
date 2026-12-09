"""The dump and the validation of a message history in pieces (TASK-220).

The app runs on a GIL build of Python. One call of compiled code (for
example ``ModelMessagesTypeAdapter.dump_json`` or ``validate_python`` of a
whole history) holds the GIL until it returns. A worker thread does not
help with such a call: the event loop waits for the GIL for the whole call.
With a history of some MB, one such call holds the loop for 100 ms or
more.

The functions here do the same work in one piece per message. The GIL can
go to the loop thread between two pieces, so a worker thread that runs them
holds the loop for one message at most. The result is the same as the
result of the whole call:

- ``dump_messages`` gives the JSON data of
  ``json.loads(ModelMessagesTypeAdapter.dump_json(messages))``.
- ``load_messages`` gives the messages of
  ``ModelMessagesTypeAdapter.validate_python(data, context=...)``, with
  the shared instructions text of Pydantic AI (one string object for equal
  instructions of the requests).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ConfigDict, TypeAdapter
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelRequest

# The configuration of ``ModelMessagesTypeAdapter``, for one message.
# The adapter is built here, at import, and not at its first use: the save,
# read and search threads can use it first at the same time.
_MESSAGE: TypeAdapter[ModelMessage] = TypeAdapter(
    ModelMessage,
    config=ConfigDict(ser_json_bytes="base64", val_json_bytes="base64"),
)
# The JSON object of a snapshot file, as the harness file store reads it.
_OBJECT: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])


def dump_messages(messages: Sequence[ModelMessage]) -> list[Any]:
    """The JSON data of ``messages``, one message at a time."""
    return [json.loads(_MESSAGE.dump_json(message)) for message in messages]


def dump_message_bytes(messages: Sequence[ModelMessage]) -> list[bytes]:
    """The JSON text of each message of ``messages``, as
    ``ModelMessagesTypeAdapter.dump_json`` writes it (TASK-200)."""
    return [_MESSAGE.dump_json(message) for message in messages]


def load_messages(data: object, context: Mapping[str, Any]) -> list[ModelMessage]:
    """The messages of the JSON data ``data``, one message at a time. Data
    that is not a list goes to the whole validation, which gives the same
    error as before."""
    if not isinstance(data, list):
        return ModelMessagesTypeAdapter.validate_python(data, context=context)
    messages = [_MESSAGE.validate_python(item, context=context) for item in data]
    # The after validator of ``ModelMessagesTypeAdapter``: equal
    # instructions share one string.
    shared: dict[str, str] = {}
    for message in messages:
        if isinstance(message, ModelRequest) and message.instructions is not None:
            message.instructions = shared.setdefault(
                message.instructions, message.instructions
            )
    return messages


def load_object(text: str) -> dict[str, object]:
    """The JSON object of a snapshot file, as the harness reads it."""
    return _OBJECT.validate_json(text)
