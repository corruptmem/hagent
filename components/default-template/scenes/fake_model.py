"""A provider with no model, to test the scenes. It speaks the Responses API.

The quick check says no to a "Good morning" and yes to each other message. A mention of
a person gets a text, a "Thank you" gets a reaction, and all other messages get a post.
A message of a program gets a question to the operator. With "FAKE ONE CHOICE" the
question is not valid, and with "FAKE ACT" it gets a call of the service.
"""

from __future__ import annotations

import json
import re
import time
from http.server import BaseHTTPRequestHandler
from typing import Any


def _texts(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _output(  # noqa: PLR0911 - one answer for each case
    body: dict[str, Any], number: int
) -> dict[str, Any]:
    """The one part of the answer."""

    def text(said: str) -> dict[str, Any]:
        part = {"type": "output_text", "text": said, "annotations": []}
        base = {"id": f"msg_{number}", "type": "message", "role": "assistant"}
        return {**base, "status": "completed", "content": [part]}

    def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        base = {"id": f"fc_{number}", "type": "function_call", "name": name}
        base |= {"call_id": f"call_{number}", "status": "completed"}
        return {**base, "arguments": json.dumps(arguments)}

    items = body["input"]
    if "<meter>" in _texts(items[-1]):
        # The agent ends each call with it. It is no part of the talk.
        items = items[:-1]
    if not body.get("tools"):
        return text("no" if "Good morning" in _texts(items) else "yes")
    if 'data source=\\"program' in _texts(items):
        if items[-1].get("type") == "function_call_output":
            return text("Fake answer to the program.")
        command = "message ask 'Fake question?' --title T --choice Yes --choice No"
        if "FAKE ONE CHOICE" in _texts(items):
            command = "message ask 'Fake question?' --title T --choice Yes"
        if "FAKE ACT" in _texts(items):
            command = "ha call-service lock.unlock --entity lock.front_door"
        return call("shell", {"command": f"# Program\nhagent-cli {command}"})
    if items[-1].get("type") == "function_call_output":
        if "The command did not run" in _texts(items[-1]):
            calls = [i for i in items if i.get("type") == "function_call"]
            return call("shell", json.loads(calls[-1]["arguments"]))
        return call("end_silently", {})
    prompt = _texts(items[-1])
    thanks = "Thank you" in prompt.rpartition('\\"text\\":')[2]
    if thanks and (found := re.search(r"hagent-cli room react (\S+) (\d+)", prompt)):
        return call("shell", {"command": f"# React\n{found[0]} 👍"})
    if "A person mentioned you" in prompt:
        return text(f"Fake answer {number}.")
    found = re.search(r"hagent-cli room post (\S+) -", prompt)
    room = found[1] if found else ""
    command = f"# Answer\nhagent-cli room post {room} 'Fake answer {number}.'"
    return call("shell", {"command": command})


class FakeProvider(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    count = 0

    def log_message(self, *_: object) -> None: ...

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        FakeProvider.count += 1
        number = FakeProvider.count
        item = _output(body, number)
        if body.get("tools") and number % 2:
            # Two agents must not work at the same speed: one posts first.
            time.sleep(0.3)
        usage = {
            "input_tokens": 1000,
            "input_tokens_details": {"cached_tokens": 600, "cache_write_tokens": 0},
            "output_tokens": 100,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 1100,
        }
        answer: dict[str, Any] = {
            "id": f"resp_{number}",
            "object": "response",
            "created_at": 1,
            "status": "completed",
            "model": body["model"],
            "output": [item],
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "usage": usage,
        }
        if not body.get("stream"):
            self._send("application/json", json.dumps(answer))
            return
        start = {**answer, "status": "in_progress", "output": [], "usage": None}
        place = {"output_index": 0, "item_id": item["id"]}
        events: list[dict[str, Any]] = [{"type": "response.created", "response": start}]
        empty: dict[str, Any] = {"arguments": ""}
        if "content" in item:
            empty = {"content": []}
        first = item | empty
        events.append(
            {"type": "response.output_item.added", "output_index": 0, "item": first}
        )
        if "content" in item:
            kind, delta = "output_text", item["content"][0]["text"]
            place |= {"content_index": 0, "logprobs": []}
        else:
            kind, delta = "function_call_arguments", item["arguments"]
        events += [
            {"type": f"response.{kind}.delta", **place, "delta": delta},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": answer},
        ]
        lines = [
            f"event: {e['type']}\ndata: {json.dumps({**e, 'sequence_number': n})}\n\n"
            for n, e in enumerate(events)
        ]
        self._send("text/event-stream", "".join(lines))

    def _send(self, kind: str, text: str) -> None:
        data = text.encode()
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
