"""The chat of the playground, made only from the recorded model calls.

A model call has no memory: each request holds the whole history. So the calls
alone give the chat. A request that continues the known history appends to it. A
request that does not (a compaction, a stopped turn, new instructions) starts a
fork: a new chat with a link to the one before it.

``Conversation`` takes each call when it starts and when it ends. It knows the
three APIs of the agent: OpenAI responses, chat completions and Anthropic
messages.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

type Json = dict[str, Any]

# The fields that hold the history. The other ones are settings of one call.
HISTORY = ("input", "messages", "instructions", "system", "tools")
# Fields that a provider adds to an answer, or that the agent does not send back.
# They do not change what the model reads.
LABELS = frozenset({"id", "status", "logprobs", "cache_control", "index", "caller"})
# OpenRouter gives the reasoning also in this field. An agent that does not send
# it back changes no text, so the page tells it at the call and starts no fork.
DETAILS = "reasoning_details"
TEXTS = frozenset({"input_text", "output_text", "text"})


# ------------------------------------------------------------------ one request


def items_of(request: Mapping[str, Any]) -> list[Json]:
    """The parts of the history in ``request``, in their order."""
    found = request.get("input", request.get("messages")) or []
    if isinstance(found, str):
        return [{"role": "user", "content": found}]
    if "messages" in request and is_anthropic(request):
        return [part for message in found for part in blocks_of(message)]
    return list(found)


def is_anthropic(request: Mapping[str, Any]) -> bool:
    return "max_tokens" in request and not any(
        m.get("role") in {"system", "developer", "tool"}
        for m in request.get("messages", ())
    )


def blocks_of(message: Mapping[str, Any]) -> list[Json]:
    """The blocks of an Anthropic message. One message can hold parts of two
    turns, so the block is the unit."""
    content = message.get("content") or []
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    return [{"role": message.get("role"), "content": [block]} for block in content]


def head_of(request: Mapping[str, Any]) -> Json:
    """What the model reads before the history."""
    return {
        "instructions": request.get("instructions", request.get("system")),
        "tools": request.get("tools") or [],
    }


def settings_of(request: Mapping[str, Any]) -> Json:
    return {k: v for k, v in request.items() if k not in HISTORY}


def same_form(value: Any) -> Any:
    """``value`` with no labels and no empty fields. The text of a message has
    one form, also when one API writes it in two."""
    if isinstance(value, Mapping):
        if value.get("type") in TEXTS and "text" in value:
            return {"text": value["text"]}
        # The input of a tool is free JSON: each of its fields counts.
        found = {
            k: v
            if k == "input"
            else _parsed(v)
            if k == "arguments" and isinstance(v, str)
            else same_form(v)
            for k, v in value.items()
            if k not in LABELS and k != DETAILS
        }
        if "role" in found:
            if found.get("type") == "message":
                del found["type"]
            if isinstance(found.get("content"), str) and found["content"]:
                found["content"] = [{"text": found["content"]}]
        return {k: v for k, v in found.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [same_form(v) for v in value]
    return value


def key_of(value: Any) -> str:
    """Two parts with the same key are the same for the model."""
    return json.dumps(same_form(value), sort_keys=True)


# ------------------------------------------------------------------- one answer


@dataclass(slots=True)
class Answer:
    """The answer of a provider. ``items`` have the form of the history. An
    answer that is not ``complete`` never became a part of it."""

    items: list[Json] = field(default_factory=list)
    response: Any = None
    usage: Json = field(default_factory=dict)
    complete: bool = False
    error: Any = None


def read_answer(text: str) -> Answer:
    """The answer in ``text``: a stream of events, also with its end missing, or
    one JSON value."""
    events = []
    for line in text.splitlines():
        if line.startswith("data: {"):
            try:
                events.append(json.loads(line[6:]))
            except ValueError:
                continue  # The last line can be half here.
    if not events:
        try:
            whole = json.loads(text)
        except ValueError:
            return Answer(error=text or None)
        return _whole(whole) if isinstance(whole, dict) else Answer(error=whole)
    kinds = {str(e.get("type", "")) for e in events}
    if any(k.startswith("response.") for k in kinds):
        return _responses(events)
    if "message_start" in kinds:
        return _anthropic(events)
    return _completions(events)


def _whole(value: Json) -> Answer:
    if value.get("error"):
        return Answer(response=value, error=value["error"])
    if "output" in value:
        items = value["output"]
    elif "choices" in value:
        items = [c["message"] for c in value["choices"]]
    else:
        items = blocks_of(value)
    return Answer(items, value, value.get("usage") or {}, complete=True)


def _responses(events: Iterable[Json]) -> Answer:
    items: dict[int, Json] = {}
    error = None
    for event in events:
        kind, index = event.get("type"), event.get("output_index", 0)
        match kind:
            case "response.completed" | "response.incomplete" | "response.failed":
                response = event["response"]
                return Answer(
                    response.get("output") or [],
                    response,
                    response.get("usage") or {},
                    complete=kind != "response.failed",
                    error=response.get("error"),
                )
            case "response.output_item.added" | "response.output_item.done":
                items[index] = event["item"]
            case "response.output_text.delta":
                _grow(items, index, "content", "output_text", event["delta"])
            case "response.reasoning_summary_text.delta":
                _grow(items, index, "summary", "summary_text", event["delta"])
            case "response.function_call_arguments.delta":
                item = items.setdefault(index, {"type": "function_call"})
                item["arguments"] = item.get("arguments", "") + event["delta"]
            case "error":
                error = event.get("error") or event
    return Answer([items[i] for i in sorted(items)], error=error)


def _grow(items: dict[int, Json], index: int, name: str, kind: str, text: str) -> None:
    """Add ``text`` to an item that still arrives."""
    parts = items.setdefault(index, {"type": "message"}).setdefault(name, [])
    if not parts:
        parts.append({"type": kind, "text": ""})
    parts[-1]["text"] += text


def _completions(events: Iterable[Json]) -> Answer:
    message: Json = {"role": "assistant"}
    found = Answer(response={})
    end = None
    for event in events:
        found.error = event.get("error") or found.error
        found.usage |= event.get("usage") or {}
        found.response |= {k: v for k, v in event.items() if k != "choices"}
        for choice in event.get("choices") or ():
            _merge(message, choice.get("delta") or {})
            end = choice.get("finish_reason") or end
    if len(message) > 1:
        found.items = [message]
    found.response["choices"] = [{"message": message, "finish_reason": end}]
    found.complete = end is not None and not found.error
    return found


def _merge(old: Json, new: Mapping[str, Any]) -> None:
    """Add a delta of a chat completion: texts grow, and the parts of a list
    have an index."""
    for name, value in new.items():
        if isinstance(value, list):
            parts = old.get(name) or []
            old[name] = parts
            for part in value:
                index = part.get("index", len(parts))
                known = next((p for p in parts if p.get("index") == index), None)
                if known is None:
                    parts.append(json.loads(json.dumps(part)))
                else:
                    _merge(known, part)
        elif isinstance(value, Mapping):
            old[name] = old.get(name) or {}
            _merge(old[name], value)
        elif isinstance(value, str) and name in {
            "content",
            "reasoning",
            "reasoning_content",
            "arguments",
            "text",
            "summary",
            "data",
        }:
            old[name] = (old.get(name) or "") + value
        elif value is not None or name not in old:
            old[name] = value


def _anthropic(events: Iterable[Json]) -> Answer:
    found = Answer(response={})
    blocks: dict[int, Json] = {}
    inputs: dict[int, str] = {}
    for event in events:
        index = event.get("index", 0)
        match event.get("type"):
            case "message_start":
                found.response = dict(event["message"])
                found.usage |= event["message"].get("usage") or {}
            case "content_block_start":
                blocks[index] = dict(event["content_block"])
            case "content_block_delta":
                delta, block = event["delta"], blocks.setdefault(index, {})
                if delta["type"] == "input_json_delta":
                    inputs[index] = inputs.get(index, "") + delta["partial_json"]
                    block["input"] = _parsed(inputs[index])
                for name in ("text", "thinking", "signature"):
                    if name in delta:
                        block[name] = block.get(name, "") + delta[name]
            case "message_delta":
                found.response |= event.get("delta") or {}
                found.usage |= event.get("usage") or {}
            case "message_stop":
                found.complete = True
            case "error":
                found.error = event.get("error") or event
    content = [blocks[i] for i in sorted(blocks)]
    found.response |= {"content": content, "usage": found.usage}
    found.items = blocks_of({"role": "assistant", "content": content})
    return found


def _parsed(text: str) -> Any:
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return text


# --------------------------------------------------------------------- the chat


@dataclass(slots=True)
class Fork:
    """One history, from its first part to its last answer.

    ``rows`` is what the page shows. A row is a part that the agent sent
    (``item``) or a ``call`` with its answer in ``output``."""

    number: int
    parent: int | None
    why: list[str]
    first_call: int
    head: Json
    rows: list[Json] = field(default_factory=list)
    known: list[str] = field(default_factory=list)


class Conversation:
    def __init__(self) -> None:
        self.forks: list[Fork] = []
        self.current: Fork | None = None  # The fork of the newest call.
        self._made: set[str] = set()  # The parts that a model wrote.
        self._detailed: dict[str, Json] = {}  # Such a part -> the row of its call.
        self._open: dict[int, tuple[Fork, Json, int]] = {}

    def start(self, number: int, request: Mapping[str, Any]) -> None:
        """A call starts: its request appends to a fork, or starts one."""
        items, head = items_of(request), head_of(request)
        keys = [key_of(i) for i in items]
        fork = next(
            (f for f in reversed(self.forks) if self._continues(f, head, keys)), None
        )
        if fork is None:
            fork = self._fork(number, head, keys)
        for item, key in zip(
            items[len(fork.known) :], keys[len(fork.known) :], strict=True
        ):
            fork.rows.append(self._row(item, key))
        for item, key in zip(items, keys, strict=True):
            if key in self._detailed and DETAILS not in item:
                self._detailed[key]["dropped"] = [DETAILS]
        fork.known = keys
        if fork.parent is not None and fork.first_call == number:
            self._mark(fork, self.forks[fork.parent])
        row: Json = {
            "type": "call",
            "number": number,
            "settings": settings_of(request),
            "output": [],
            "complete": False,
        }
        fork.rows.append(row)
        self._open[number] = (fork, row, len(keys))
        self.current = fork

    def end(self, number: int, answer: Answer) -> None:
        """A call ended. Only a complete answer becomes a part of the history."""
        fork, row, length = self._open.pop(number)
        row |= {"output": answer.items, "complete": answer.complete}
        row["error"] = answer.error
        if not answer.complete:
            return
        keys = [key_of(i) for i in answer.items]
        self._made.update(keys)
        self._detailed |= {
            key: row
            for item, key in zip(answer.items, keys, strict=True)
            if item.get(DETAILS)
        }
        if len(fork.known) == length:
            fork.known = fork.known + keys

    @staticmethod
    def _continues(fork: Fork, head: Json, keys: Sequence[str]) -> bool:
        return fork.head == head and keys[: len(fork.known)] == fork.known

    def _fork(self, number: int, head: Json, keys: Sequence[str]) -> Fork:
        parent: Fork | None = None
        why: list[str] = []
        if self.forks:
            # The one with the longest common start. With no difference, the
            # newest one.
            parent = max(self.forks, key=lambda f: (_shared(f.known, keys), f.number))
            why = [
                f"the {name} changed"
                for name in ("instructions", "tools")
                if head[name] != parent.head[name]
            ]
            if gone := (Counter(parent.known) - Counter(keys)).total():
                parts = "part is" if gone == 1 else "parts are"
                why.append(f"{gone} earlier {parts} gone or changed")
        fork = Fork(
            len(self.forks),
            None if parent is None else parent.number,
            why,
            number,
            head,
        )
        self.forks.append(fork)
        return fork

    def _row(self, item: Json, key: str) -> Json:
        """A part that the agent sent. A part in the name of the model that no
        model wrote comes from the program of the agent."""
        speaks = item.get("role") == "assistant" or item.get("type") in {
            "function_call",
            "reasoning",
        }
        by = "agent" if not speaks else "model" if key in self._made else "program"
        return {"type": "item", "item": item, "by": by}

    @staticmethod
    def _mark(fork: Fork, parent: Fork) -> None:
        """Mark the parts that replace older ones: they are not in the parent,
        but a part after them is."""
        left = Counter(parent.known)
        old = []
        for key in fork.known:
            old.append(left[key] > 0)
            left[key] -= 1
        last = max((i for i, known in enumerate(old) if known), default=-1)
        for row, known in zip(fork.rows[: last + 1], old, strict=False):
            if not known:
                row["rewritten"] = True


def _shared(a: Sequence[str], b: Sequence[str]) -> int:
    count = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        count += 1
    return count


def history_at(fork: Fork, number: int) -> list[Json]:
    """The history of call ``number`` as the page shows it: each part above the
    call, with the complete answers of the calls before it."""
    found: list[Json] = []
    for row in fork.rows:
        if row["type"] == "call" and row["number"] == number:
            return found
        found += _parts(row)
    raise KeyError(number)


def _parts(row: Json) -> list[Json]:
    """What a row adds to the history."""
    if row["type"] == "item":
        return [row["item"]]
    return list(row["output"]) if row["complete"] else []
