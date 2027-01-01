"""A fake model provider behind the channel, in its three API forms.

It is as strict as the real ones about the parts of a history that a change of
the model can break. Each turn gets a shell call with reasoning, then a text. A
turn that nobody waits for ends with ``end_silently``.

The Anthropic form has a prompt cache with the rules of the provider
(``PromptCache``), so a test can read the tokens that a call reads and writes.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx2

RESPONSES = "/llm/openai/v1/responses"
CHAT = "/llm/openai/v1/chat/completions"
MESSAGES = "/llm/anthropic/v1/messages"
COMMAND = {"command": "# Read the sensor\necho 4 degrees"}
SECRET = "encrypted-"
SIGNATURE = "signature-"
THOUGHT = "A thought in plain text."


def without_meter(body: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """``body`` with no meter at its end, and the text of the meter. The marks of the
    prompt cache stay."""
    name = "input" if "input" in body else "messages"
    *before, last = body[name]
    content = last.get("content")
    blocks = content if isinstance(content, list) else [{"text": content}]
    text = blocks[-1].get("text") if blocks else None
    if not isinstance(text, str) or not text.startswith("<meter>"):
        return body, ""
    if len(blocks) > 1:
        before.append({**last, "content": blocks[:-1]})
    return {**body, name: before}, text


def _sse(events: list[dict[str, Any]], *, names: bool) -> httpx2.Response:
    text = "".join(
        (f"event: {e['type']}\n" if names else "") + f"data: {json.dumps(e)}\n\n"
        for e in events
    )
    return httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )


SECONDS = {"5m": 300, "1h": 3600}
# How many blocks before a mark the provider looks for an older entry.
LOOKBACK = 20


def _tokens(blocks: list[str]) -> int:
    return sum(len(b) // 4 for b in blocks)


def _unmarked(value: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in value.items() if k != "cache_control"})


@dataclass
class PromptCache:
    """The cache of Anthropic. An entry is the start of a prompt up to a mark:
    the tools, then the system blocks, then the messages. A call reads the
    longest entry that ends at most ``LOOKBACK`` blocks before one of its marks,
    and writes the rest up to its last mark. ``now`` is the clock in seconds. A
    read starts the lifetime of an entry again."""

    now: float = 0
    entries: dict[tuple[str, ...], tuple[float, str]] = field(default_factory=dict)

    def use(self, body: dict[str, Any]) -> dict[str, Any]:
        """The usage of a call."""
        blocks: list[str] = []
        marks: list[tuple[int, str]] = []

        def add(value: dict[str, Any], *where: str) -> None:
            blocks.append("".join(where) + _unmarked(value))
            if mark := value.get("cache_control"):
                assert mark["type"] == "ephemeral"
                marks.append((len(blocks), mark.get("ttl", "5m")))

        for tool in body["tools"]:
            add(tool)
        for block in body["system"]:
            add(block)
        # A change of one of these fields ends the cache of the messages.
        names = ("tool_choice", "thinking", "output_config")
        form = json.dumps([body.get(name) for name in names])
        for message in body["messages"]:
            for block in message["content"]:
                add(block, form, message["role"])
        if top := body.get("cache_control"):
            marks.append((len(blocks), top.get("ttl", "5m")))
        assert len(marks) <= 4
        ages = [SECONDS[ttl] for _, ttl in marks]
        assert ages == sorted(ages, reverse=True), "a longer lifetime comes first"
        self.entries = {k: v for k, v in self.entries.items() if v[0] > self.now}
        read = 0
        for end, _ in marks:
            for size in range(end, max(0, end - LOOKBACK), -1):
                if (found := tuple(blocks[:size])) in self.entries:
                    _, ttl = self.entries[found]
                    self.entries[found] = (self.now + SECONDS[ttl], ttl)
                    read = max(read, size)
                    break
        written = {"5m": 0, "1h": 0}
        done = read
        for end, ttl in marks:
            if end > done:
                written[ttl] += _tokens(blocks[done:end])
                done = end
            self.entries[tuple(blocks[:end])] = (self.now + SECONDS[ttl], ttl)
        return {
            "input_tokens": _tokens(blocks[done:]),
            "cache_read_input_tokens": _tokens(blocks[:read]),
            "cache_creation_input_tokens": sum(written.values()),
            "cache_creation": {
                "ephemeral_5m_input_tokens": written["5m"],
                "ephemeral_1h_input_tokens": written["1h"],
            },
        }


def _nobody_waits(body: dict[str, Any]) -> bool:
    """True when the newest prompt of an inbox item says so."""
    newest = json.dumps(body).rpartition("[inbox item ")[2]
    quiet = ("[Nobody waits", "[Another agent mentioned you", "[A room that you follow")
    return any(note in newest for note in quiet)


@dataclass
class Provider:
    """``seen`` holds the path, the headers and the body of each request.
    ``used`` holds the usage of each Anthropic call, and ``meters`` the meter of each
    call."""

    seen: list[tuple[str, httpx2.Headers, dict[str, Any]]] = field(default_factory=list)
    meters: list[str] = field(default_factory=list)
    cache: PromptCache = field(default_factory=PromptCache)
    used: list[dict[str, Any]] = field(default_factory=list)
    # What OpenRouter says that each call cost.
    cost: float | None = None

    def bodies(self, path: str) -> list[dict[str, Any]]:
        return [body for p, _, body in self.seen if p == path]

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        path = request.url.path
        self.seen.append((path, request.headers, body))
        number = len(self.seen)
        whole = body
        body, meter = without_meter(body)
        self.meters.append(meter)
        if path == RESPONSES:
            return self._responses(body, number)
        if path == CHAT:
            return self._chat(body, number)
        assert path == MESSAGES
        return self._messages(body, number, self.cache.use(whole))

    # ------------------------------------------------------------ responses

    def _responses(self, body: dict[str, Any], number: int) -> httpx2.Response:
        items = body["input"]
        calls: set[str] = set()
        for item, after in zip(items, [*items[1:], None], strict=True):
            match item.get("type"):
                case "reasoning":
                    # Only the own encrypted reasoning, with the item after it.
                    assert item["encrypted_content"].startswith(SECRET)
                    assert item.get("id", "rs_").startswith("rs_")
                    assert after is not None
                case "function_call":
                    assert item.get("id", "fc_").startswith("fc_")
                    assert len(item["call_id"]) <= 64
                    calls.add(item["call_id"])
                case "function_call_output":
                    calls.remove(item["call_id"])
                case kind:
                    assert kind in (None, "message")
                    assert item["role"] in {"user", "assistant", "system", "developer"}
                    text = re.search(r"Done (\d+)", str(item["content"]))
                    if text and self.seen[int(text[1]) - 1][0] == RESPONSES:
                        # OpenAI wants the label of its own text back.
                        assert item["phase"] == "final_answer"
        assert not calls
        done = items[-1].get("type") == "function_call_output"
        output: list[dict[str, Any]] = [
            {
                "id": f"rs_{number}",
                "type": "reasoning",
                "summary": [],
                "encrypted_content": f"{SECRET}{number}",
            }
        ]
        if done and not _nobody_waits(body):
            text = {"type": "output_text", "text": f"Done {number}.", "annotations": []}
            output.append(
                {
                    "id": f"msg_{number}",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "phase": "final_answer",
                    "content": [text],
                }
            )
        else:
            output.append(
                {
                    "id": f"fc_{number}",
                    "type": "function_call",
                    "call_id": f"call_{number}",
                    "name": "end_silently" if done else "shell",
                    "arguments": json.dumps({} if done else COMMAND),
                    "status": "completed",
                }
            )
        answer = {
            "id": f"resp_{number}",
            "object": "response",
            "created_at": 1,
            "status": "completed",
            "model": body["model"],
            "output": output,
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "usage": {
                "input_tokens": 100,
                "input_tokens_details": {"cached_tokens": 60, "cache_write_tokens": 0},
                "output_tokens": 20,
                "output_tokens_details": {"reasoning_tokens": 8},
                "total_tokens": 120,
            },
        }
        if not body.get("stream"):
            return httpx2.Response(200, json=answer)
        start = {**answer, "status": "in_progress", "output": [], "usage": None}
        events: list[dict[str, Any]] = [{"type": "response.created", "response": start}]
        for index, item in enumerate(output):
            place = {"output_index": index, "item_id": item["id"]}
            first = {**item}
            first |= {"arguments": ""} if "arguments" in item else {}
            first |= {"content": []} if "content" in item else {}
            events.append(
                {
                    "type": "response.output_item.added",
                    "output_index": index,
                    "item": first,
                }
            )
            if "arguments" in item:
                kind = "response.function_call_arguments.delta"
                events.append({"type": kind, **place, "delta": item["arguments"]})
            if "content" in item:
                delta = item["content"][0]["text"]
                kind = "response.output_text.delta"
                place |= {"content_index": 0, "logprobs": []}
                events.append({"type": kind, **place, "delta": delta})
            events.append(
                {
                    "type": "response.output_item.done",
                    "output_index": index,
                    "item": item,
                }
            )
        events.append({"type": "response.completed", "response": answer})
        return _sse(
            [{**e, "sequence_number": n} for n, e in enumerate(events)], names=True
        )

    # ----------------------------------------------------- chat completions

    def _chat(self, body: dict[str, Any], number: int) -> httpx2.Response:
        open_calls: set[str] = set()
        for old in body["messages"]:
            if old["role"] == "tool":
                open_calls.remove(old["tool_call_id"])
                continue
            assert not open_calls
            assert old["role"] in {"user", "assistant", "system", "developer"}
            allowed = {"role", "content", "tool_calls", "reasoning"}
            assert old.keys() <= allowed, old
            open_calls = {c["id"] for c in old.get("tool_calls") or ()}
        assert not open_calls
        assert SECRET not in json.dumps(body)
        assert SIGNATURE not in json.dumps(body)
        message: dict[str, Any] = {"role": "assistant", "reasoning": THOUGHT}
        done = body["messages"][-1]["role"] == "tool"
        text = done and not _nobody_waits(body)
        if text:
            message["content"] = f"Done {number}."
        else:
            function = {"name": "shell", "arguments": json.dumps(COMMAND)}
            if done:
                function = {"name": "end_silently", "arguments": "{}"}
            call = {"index": 0, "id": f"call_{number}", "type": "function"}
            message["tool_calls"] = [{**call, "function": function}]
        base = {
            "id": f"chatcmpl-{number}",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": body["model"],
        }
        finish = "stop" if text else "tool_calls"
        usage: dict[str, Any] = {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "total_tokens": 120,
        }
        if self.cost is not None:
            usage["cost"] = self.cost
        if not body.get("stream"):
            choice = {"index": 0, "message": message, "finish_reason": finish}
            answer = {**base, "object": "chat.completion", "choices": [choice]}
            return httpx2.Response(200, json={**answer, "usage": usage})
        choices = [
            {"index": 0, "delta": message, "finish_reason": None},
            {"index": 0, "delta": {}, "finish_reason": finish},
        ]
        chunks: list[dict[str, Any]] = [{**base, "choices": [c]} for c in choices]
        chunks.append({**base, "choices": [], "usage": usage})
        return _sse(chunks, names=False)

    # ------------------------------------------------------------- messages

    def _messages(
        self, body: dict[str, Any], number: int, usage: dict[str, Any]
    ) -> httpx2.Response:
        open_calls: set[str] = set()
        for message in body["messages"]:
            blocks = message["content"]
            assert isinstance(blocks, list)
            results = {b["tool_use_id"] for b in blocks if b["type"] == "tool_result"}
            assert results == open_calls
            calls = [b["id"] for b in blocks if b["type"] == "tool_use"]
            assert all(re.fullmatch(r"[a-zA-Z0-9_-]+", c) for c in calls)
            open_calls = set(calls)
            signed = [b["signature"] for b in blocks if b["type"] == "thinking"]
            assert all(s.startswith(SIGNATURE) for s in signed)
        assert not open_calls
        assert SECRET not in json.dumps(body)
        # The result of ``end_silently`` and the next prompt are one message.
        done = body["messages"][-1]["content"][-1]["type"] == "tool_result"
        text = done and not _nobody_waits(body)
        self.used.append(usage)
        thinking = {"type": "thinking", "thinking": "", "signature": ""}
        events: list[dict[str, Any]] = [
            {
                "type": "message_start",
                "message": {
                    "id": f"msg_{number}",
                    "type": "message",
                    "role": "assistant",
                    "model": body["model"].removeprefix("anthropic/"),
                    "content": [],
                    "stop_reason": None,
                    "usage": {**usage, "output_tokens": 1},
                },
            },
            {"type": "content_block_start", "index": 0, "content_block": thinking},
            _delta(0, {"type": "thinking_delta", "thinking": THOUGHT}),
            _delta(0, {"type": "signature_delta", "signature": f"{SIGNATURE}{number}"}),
            {"type": "content_block_stop", "index": 0},
        ]
        if text:
            block: dict[str, Any] = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": f"Done {number}."}
        else:
            name, args = ("end_silently", {}) if done else ("shell", COMMAND)
            block = {"type": "tool_use", "id": f"toolu_{number}", "name": name}
            block["input"] = {}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(args)}
        stop = {"stop_reason": "end_turn" if text else "tool_use"}
        if not body.get("stream"):
            thought = {"thinking": THOUGHT, "signature": f"{SIGNATURE}{number}"}
            full = {"text": f"Done {number}."} if text else {"input": args}
            content = [{**thinking, **thought}, {**block, **full}]
            answer = {**events[0]["message"], **stop, "content": content}
            answer["usage"] = {**usage, "output_tokens": 20}
            return httpx2.Response(200, json=answer)
        events += [
            {"type": "content_block_start", "index": 1, "content_block": block},
            _delta(1, delta),
            {"type": "content_block_stop", "index": 1},
            {"type": "message_delta", "delta": stop, "usage": {"output_tokens": 20}},
            {"type": "message_stop"},
        ]
        return _sse(events, names=True)


def _delta(index: int, delta: dict[str, Any]) -> dict[str, Any]:
    return {"type": "content_block_delta", "index": index, "delta": delta}
