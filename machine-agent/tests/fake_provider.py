"""A fake model provider behind the channel, in its three API forms.

It is as strict as the real ones about the parts of a history that a change of
the model can break. Each turn gets a shell call with reasoning, then a text.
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
COMMAND = {"command": "echo 4 degrees", "summary": "Read the sensor"}
SECRET = "encrypted-"
SIGNATURE = "signature-"
THOUGHT = "A thought in plain text."


def _sse(events: list[dict[str, Any]], *, names: bool) -> httpx2.Response:
    text = "".join(
        (f"event: {e['type']}\n" if names else "") + f"data: {json.dumps(e)}\n\n"
        for e in events
    )
    return httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )


@dataclass
class Provider:
    """``seen`` holds the path, the headers and the body of each request."""

    seen: list[tuple[str, httpx2.Headers, dict[str, Any]]] = field(default_factory=list)

    def bodies(self, path: str) -> list[dict[str, Any]]:
        return [body for p, _, body in self.seen if p == path]

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        path = request.url.path
        self.seen.append((path, request.headers, body))
        number = len(self.seen)
        if path == RESPONSES:
            return self._responses(body, number)
        if path == CHAT:
            return self._chat(body, number)
        assert path == MESSAGES
        return self._messages(body, number)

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
        if done:
            text = {"type": "output_text", "text": f"Done {number}.", "annotations": []}
            output.append(
                {
                    "id": f"msg_{number}",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [text],
                }
            )
        else:
            output.append(
                {
                    "id": f"fc_{number}",
                    "type": "function_call",
                    "call_id": f"call_{number}",
                    "name": "shell",
                    "arguments": json.dumps(COMMAND),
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
        if done:
            message["content"] = f"Done {number}."
        else:
            function = {"name": "shell", "arguments": json.dumps(COMMAND)}
            call = {"index": 0, "id": f"call_{number}", "type": "function"}
            message["tool_calls"] = [{**call, "function": function}]
        assert body["stream"]
        base = {
            "id": f"chatcmpl-{number}",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": body["model"],
        }
        finish = "stop" if done else "tool_calls"
        usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        choices = [
            {"index": 0, "delta": message, "finish_reason": None},
            {"index": 0, "delta": {}, "finish_reason": finish},
        ]
        chunks: list[dict[str, Any]] = [{**base, "choices": [c]} for c in choices]
        chunks.append({**base, "choices": [], "usage": usage})
        return _sse(chunks, names=False)

    # ------------------------------------------------------------- messages

    def _messages(self, body: dict[str, Any], number: int) -> httpx2.Response:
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
        last = body["messages"][-1]["content"]
        done = any(b["type"] == "tool_result" for b in last)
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
                    "usage": {"input_tokens": 100, "output_tokens": 1},
                },
            },
            {"type": "content_block_start", "index": 0, "content_block": thinking},
            _delta(0, {"type": "thinking_delta", "thinking": THOUGHT}),
            _delta(0, {"type": "signature_delta", "signature": f"{SIGNATURE}{number}"}),
            {"type": "content_block_stop", "index": 0},
        ]
        if done:
            block: dict[str, Any] = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": f"Done {number}."}
        else:
            block = {"type": "tool_use", "id": f"toolu_{number}", "name": "shell"}
            block["input"] = {}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(COMMAND)}
        stop = {"stop_reason": "end_turn" if done else "tool_use"}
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
