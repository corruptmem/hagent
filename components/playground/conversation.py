"""The chat of one agent, made only from the recorded model calls.

A model call has no memory: each request holds the whole history. So the calls
alone give the chat. A request that continues the known history appends to it. A
request that does not (a compaction, a stopped turn, new instructions) starts a
fork: a new chat with a link to the one before it. A request with nothing in common
with the earlier ones, for example the quick check of a room, has no link.

Calls can run at the same time. Then each one has its own fork, because the answer of
one is no part of the history of the other.

A **decision call** asks typed questions about some values, and the answers are
probabilities. It has no history, so each one is a chat of its own with no link.

``Conversation`` takes each call when it starts and when it ends. It knows the
four APIs of the agent: OpenAI responses, OpenAI decisions, chat completions and
Anthropic messages. An answer in another form shows as it is.

It has only the standard library and ``withhold.py`` of the scenes.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from withhold import events_of

type Json = dict[str, Any]

# The fields that hold the history. The other ones are settings of one call.
HISTORY = ("input", "messages", "instructions", "system", "tools", "questions")
# Fields that a provider adds to an answer, or that the agent does not send back.
# They do not change what the model reads.
LABELS = frozenset(
    {
        "id",
        "status",
        "logprobs",
        "cache_control",
        "prompt_cache_breakpoint",
        "index",
        "caller",
    }
)
# OpenRouter gives the reasoning also in this field. An agent that does not send
# it back changes no text, so the page tells it at the call and starts no fork.
DETAILS = "reasoning_details"
TEXTS = frozenset({"input_text", "output_text", "text"})


# ------------------------------------------------------------------ one request


def is_decision(request: Mapping[str, Any]) -> bool:
    return "questions" in request


def items_of(request: Mapping[str, Any]) -> list[Json]:
    """The parts of the history in ``request``, in their order. The questions of a
    decision call come last, as one part."""
    if is_decision(request):
        rest = {k: v for k, v in request.items() if k != "questions"}
        return [*items_of(rest), {"questions": request["questions"]}]
    found = request.get("input", request.get("messages")) or []
    if isinstance(found, str):
        return [{"role": "user", "content": found}]
    # An agent can send any form. Each part here is an object, so the page can show it.
    found = found if isinstance(found, list) else [found]
    items = [i if isinstance(i, dict) else {"content": i} for i in found]
    if "messages" in request and is_anthropic(items, request):
        return [part for message in items for part in blocks_of(message)]
    return items


def without_meter(items: list[Json]) -> tuple[list[Json], str]:
    """``items`` with no meter at their end, and the text of the meter. The default
    agent adds this block to one call, so it is no part of the history."""
    if items and items[-1].get("role") == "user":
        text = "".join(texts_of(items[-1]))
        if text.startswith("<meter>") and text.endswith("</meter>"):
            return items[:-1], text
    return items, ""


def is_anthropic(messages: Iterable[Json], request: Mapping[str, Any]) -> bool:
    return "max_tokens" in request and not any(
        m.get("role") in {"system", "developer", "tool"} for m in messages
    )


def blocks_of(message: Mapping[str, Any]) -> list[Json]:
    """The blocks of an Anthropic message. One message can hold parts of two
    turns, so the block is the unit."""
    content = message.get("content") or []
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    elif not isinstance(content, list):
        content = [content]
    return [{"role": message.get("role"), "content": [block]} for block in content]


def texts_of(item: Mapping[str, Any]) -> Iterator[str]:
    """The texts of one part of the history. Parts with another form have none."""
    content = item.get("content")
    for part in content if isinstance(content, list) else [content]:
        text = part.get("text") if isinstance(part, dict) else part
        if isinstance(text, str):
            yield text


def head_of(request: Mapping[str, Any]) -> Json:
    """What the model reads before the history."""
    return {
        "instructions": request.get("instructions", request.get("system")),
        "tools": request.get("tools") or [],
    }


def settings_of(request: Mapping[str, Any]) -> Json:
    """The settings of a call. An OpenAI request keeps the first effort of the chat, so
    that the prompt cache stays. A later one is an item of the input, and the last one
    applies."""
    found = {k: v for k, v in request.items() if k not in HISTORY}
    items = request.get("input")
    for item in reversed(items if isinstance(items, list) else []):
        if (
            isinstance(item, dict)
            and item.get("type") == "configuration_update"
            and isinstance(new := item.get("reasoning"), dict)
        ):
            found["reasoning"] = {**(found.get("reasoning") or {}), **new}
            break
    return found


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
        # A mark of the prompt cache makes a list of the text of a tool result.
        if isinstance(found.get("output"), str) and found["output"]:
            found["output"] = [{"text": found["output"]}]
        return {k: v for k, v in found.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [same_form(v) for v in value]
    return value


def key_of(value: Any) -> str:
    """Two parts with the same key are the same for the model. The key is short: each
    chat keeps the ones of its whole history."""
    text = json.dumps(same_form(value), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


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


def read_answer(text: str, status: int = 200) -> Answer:
    """The answer in ``text``: a stream of events, also with its end missing, or
    one JSON value. With the status of a failure it is only an error."""
    if not 200 <= status < 300:  # noqa: PLR2004 - the statuses of a success
        try:
            value = json.loads(text)
        except ValueError:
            value = text or f"status {status}"
        inner = value.get("error") if isinstance(value, dict) else None
        return Answer(error=inner or value)
    events = events_of(text)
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


def _usage(value: Mapping[str, Any]) -> Json:
    """A provider can send any value."""
    found = value.get("usage")
    return found if isinstance(found, dict) else {}


def _whole(value: Json) -> Answer:
    if value.get("error"):
        return Answer(response=value, error=value["error"])
    if "output" in value:
        items = value["output"]
    elif "choices" in value:
        items = [c["message"] for c in value["choices"]]
    elif "content" in value:
        items = blocks_of(value)
    else:
        items = [{k: v for k, v in value.items() if k != "usage"}]
    return Answer(items, value, _usage(value), complete=True)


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
                    _usage(response),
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
    # A request can ask for more than one answer. ``index`` names the answer.
    messages: dict[int, Json] = {}
    ends: dict[int, Any] = {}
    found = Answer(response={})
    for event in events:
        found.error = event.get("error") or found.error
        found.usage |= _usage(event)
        found.response |= {k: v for k, v in event.items() if k != "choices"}
        for choice in event.get("choices") or ():
            index = choice.get("index", 0)
            message = messages.setdefault(index, {"role": "assistant"})
            _merge(message, choice.get("delta") or {})
            ends[index] = choice.get("finish_reason") or ends.get(index)
    found.items = [messages[i] for i in sorted(messages) if len(messages[i]) > 1]
    found.response["choices"] = [
        {"index": i, "message": messages[i], "finish_reason": ends[i]}
        for i in sorted(messages)
    ]
    found.complete = bool(ends) and None not in ends.values() and not found.error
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
                found.usage |= _usage(event["message"])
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
                found.usage |= _usage(event)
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


@dataclass(slots=True, eq=False)
class Fork:
    """One history, from its first part to its last answer.

    ``rows`` is what the page shows. A row is a part that the agent sent
    (``item``) or a ``call`` with its answer in ``output``. ``calls`` has the rows of
    the calls that the record still holds."""

    number: int
    parent: int | None
    why: list[str]
    first_call: int
    head: Json
    alone: bool = False  # A decision call: no other call continues it.
    rows: list[Json] = field(default_factory=list)
    known: list[str] = field(default_factory=list)
    calls: dict[int, Json] = field(default_factory=dict)


class Conversation:
    def __init__(self) -> None:
        self.forks: dict[int, Fork] = {}
        self.current: Fork | None = None  # The fork of the newest call.
        self._count = 0
        self._made: set[str] = set()  # The parts that a model wrote.
        # Such a part -> its fork and the row of its call.
        self._detailed: dict[str, tuple[Fork, Json]] = {}
        self._open: dict[int, tuple[Fork, Json]] = {}

    def start(self, number: int, request: Mapping[str, Any]) -> None:
        """A call starts: its request appends to a fork, or starts one."""
        items, meter = without_meter(items_of(request))
        head = head_of(request)
        keys = [key_of(i) for i in items]
        busy = {fork.number for fork, _ in self._open.values()}
        alone = is_decision(request)
        chats = [] if alone else [f for f in self.forks.values() if not f.alone]
        fits = [f for f in reversed(chats) if self._continues(f, head, keys)]
        fork = next((f for f in fits if f.number not in busy), None)
        if fork is None:
            fork = self._fork(number, head, keys, fits[0] if fits else None, chats)
            fork.alone = alone
        for item, key in zip(
            items[len(fork.known) :], keys[len(fork.known) :], strict=True
        ):
            fork.rows.append(self._row(item, key))
        for item, key in zip(items, keys, strict=True):
            if key in self._detailed and DETAILS not in item:
                row = self._detailed[key][1]
                if not row.get("gone"):
                    row["dropped"] = [DETAILS]
        fork.known = keys
        if fork.parent is not None and fork.first_call == number:
            self._mark(fork, self.forks[fork.parent])
        row = {
            "type": "call",
            "number": number,
            "settings": settings_of(request) | ({"meter": meter} if meter else {}),
            "output": [],
            "complete": False,
        }
        fork.rows.append(row)
        fork.calls[number] = row
        self._open[number] = (fork, row)
        self.current = fork

    def end(self, number: int, answer: Answer) -> None:
        """A call ended. Only a complete answer becomes a part of the history."""
        if number not in self._open:
            return  # ``drop`` took it.
        fork, row = self._open.pop(number)
        row |= {"output": answer.items, "complete": answer.complete}
        row["error"] = answer.error
        if not answer.complete:
            return
        keys = [key_of(i) for i in answer.items]
        self._made.update(keys)
        self._detailed |= {
            key: (fork, row)
            for item, key in zip(answer.items, keys, strict=True)
            if item.get(DETAILS)
        }
        fork.known = fork.known + keys

    def drop(self, number: int) -> Fork | None:
        """The record of a call is gone. The later calls of its fork need the answer: it
        is a part of their history. All the rest goes, and a fork goes with its last
        call. So the memory has only what the held calls have too. The result is the
        fork that had the call."""
        self._open.pop(number, None)
        fork = next((f for f in self.forks.values() if number in f.calls), None)
        if fork is None:
            return None
        row = fork.calls.pop(number)
        if fork.calls:
            if row["complete"] and row["output"]:
                for name in row.keys() - {"type", "number", "output", "complete"}:
                    del row[name]
                row["gone"] = True
            else:
                fork.rows = [r for r in fork.rows if r is not row]
            return fork
        del self.forks[fork.number]
        self._detailed = {k: v for k, v in self._detailed.items() if v[0] is not fork}
        self._made &= {key for f in self.forks.values() for key in f.known}
        if self.current is fork:
            self.current = next(reversed(self.forks.values()), None)
        return fork

    @staticmethod
    def _continues(fork: Fork, head: Json, keys: Sequence[str]) -> bool:
        return fork.head == head and keys[: len(fork.known)] == fork.known

    def _fork(
        self,
        number: int,
        head: Json,
        keys: Sequence[str],
        busy: Fork | None,
        chats: Sequence[Fork],
    ) -> Fork:
        """A new fork. ``busy`` is the one that it would continue, but another call of
        this fork still runs. ``chats`` are the forks that can be before it."""
        parent = busy or self._parent(head, keys, chats)
        why = ["another call ran at the same time"] if busy else []
        if parent is not None and not busy:
            why = [
                f"the {name} changed"
                for name in ("instructions", "tools")
                if head[name] != parent.head[name]
            ]
            if gone := (Counter(parent.known) - Counter(keys)).total():
                parts = "part is" if gone == 1 else "parts are"
                why.append(f"{gone} earlier {parts} gone or changed")
        fork = Fork(
            self._count, None if parent is None else parent.number, why, number, head
        )
        self._count += 1
        self.forks[fork.number] = fork
        return fork

    @staticmethod
    def _parent(head: Json, keys: Sequence[str], chats: Sequence[Fork]) -> Fork | None:
        """The fork with the longest common start, then the one with the most common
        parts, then one with the same instructions and tools, then the newest one."""
        wanted = Counter(keys)

        def common(fork: Fork) -> tuple[int, int, bool]:
            same = (Counter(fork.known) & wanted).total()
            return _shared(fork.known, keys), same, fork.head == head

        best = max(chats, key=lambda f: (common(f), f.number), default=None)
        return best if best is not None and any(common(best)) else None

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


def history_at(rows: Iterable[Json], number: int) -> list[Json]:
    """The history of call ``number`` as the page shows it: each part above the
    call, with the complete answers of the calls before it."""
    found: list[Json] = []
    for row in rows:
        if row["type"] == "call" and row["number"] == number:
            return found
        if row["type"] == "item":
            found.append(row["item"])
        elif row["complete"]:
            found += row["output"]
    raise KeyError(number)
