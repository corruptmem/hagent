"""The scripted model of the playground: a model server with no model.

It speaks the Responses API of OpenAI. The app sends the calls of the agents here
when the playground runs with no key (``app.py``). It has a few fixed answers, so a
chat costs nothing and a test gets the same result each time:

- a text with ``run: <command>`` makes the agent run this command in its shell. The
  answer then shows the output;
- ``turn on the kitchen light`` and ``turn off the kitchen light`` do that with
  hagent-cli. With no access to the light, the agent asks for it, and it does the
  work after the approval;
- each other text gets a short help text.

The words work in a chat message, in a room and in the text of a wake. An agent that
nobody waits for ends its turn with no text, as a real model must do.

**This server runs commands that stand in a chat.** So it takes only the dummy key of
the playground. It refuses a call with any other key, and never prints one.

The call goes through ``answer``. Another program can stand in its place, for example
one that sends the call to a real provider and records it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from aiohttp import web

LOG = logging.getLogger("playground.model")

# No secret: it only tells the calls of the scripted mode from others.
DUMMY_KEY = "playground-no-key"
LIGHT = "light.kitchen_lights"
HELP = (
    "I am the scripted model of the playground. I know these texts:\n\n"
    "- `turn on the kitchen light`, `turn off the kitchen light`\n"
    "- `run: <command>`, for example `run: hagent-cli self get`\n\n"
    "Set a model key to talk to a real model."
)
# The marks of a prompt that nobody waits for (agentd/prompts.py). The tests of the
# agent use the same ones.
QUIET = ("[Nobody waits", "[Another agent mentioned you", "[A room that you follow")
APPROVED = "[The operator decided on your request and can wait for the result."
CHECK = "Must the agent read the new messages now?"
_FRAME = re.compile(r"<data source=\"[^\"]*\">\n(.*?)\n</data>", re.DOTALL)
_RUN = re.compile(r"\brun: *(\S.*)")
_PROCESS = re.compile(r"^PID: \d+ ", re.MULTILINE)
_LIGHT = re.compile(r"\bturn (on|off) the kitchen lights?\b", re.IGNORECASE)

type Json = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Answer:
    """What the model does: say a text, or call one tool."""

    text: str = ""
    tool: str = ""
    arguments: Json | None = None


def light_command(state: str) -> str:
    """Switch the light, or ask for the access when hagent refuses it."""
    return (
        f"# Turn {state} the kitchen light\n"
        f"hagent-cli ha call-service light.turn_{state} --entity {LIGHT}"
        " > /tmp/light 2>&1\n"
        "case $? in\n"
        f"0) echo 'The kitchen light is {state}.' ;;\n"
        "6) hagent-cli request create --reason 'To switch the kitchen light'"
        f" --control {LIGHT} --service light.turn_on --service light.turn_off"
        " > /tmp/light 2>&1 && echo 'I have no access to the kitchen light, so I"
        " asked you for it.' || cat /tmp/light ;;\n"
        "*) cat /tmp/light ;;\n"
        "esac"
    )


def _strings(value: Any) -> Iterator[str]:
    """Each text in a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _data_texts(data: Any) -> Iterator[str]:
    """The texts of one frame. A room shows its old messages too: only the message of
    this item and the new messages of people count, the newest first."""
    if not isinstance(data, dict) or not {"messages", "members"} & data.keys():
        yield from _strings(data)
        return
    yield str(data.get("text") or "")
    for message in reversed(data.get("messages") or []):
        person = (message.get("sender") or {}).get("kind") == "person"
        if message.get("new") and person:
            yield str(message.get("text") or "")


def texts(prompt: str) -> Iterator[str]:
    """The texts of a prompt: first the plain text, then the ones in the data."""
    yield _FRAME.sub("", prompt)
    for frame in _FRAME.finditer(prompt):
        with contextlib.suppress(ValueError):
            yield from _data_texts(json.loads(frame[1]))


def command_of(prompt: str) -> str | None:
    """The command that a prompt asks for."""
    for text in texts(prompt):
        if found := _RUN.search(text):
            return found[1].strip()
        if found := _LIGHT.search(text):
            return light_command(found[1].lower())
    return None


def _content(item: Json) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content
    return "\n".join(str(part.get("text", "")) for part in content or ())


def decide(body: Json) -> Answer:
    """The answer to one model call."""
    items = body["input"]
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    prompts = [_content(i) for i in items if i.get("role") == "user"]
    prompt = prompts[-1] if prompts else ""
    if CHECK in prompt:
        # The quick check of a room: only a message with a command is news.
        return Answer("yes" if command_of(prompt) else "no")
    # The newest inbox item can have more than one prompt.
    newest = next((p for p in reversed(prompts) if "[inbox item " in p), prompt)
    quiet = any(mark in newest for mark in QUIET)
    if items and items[-1].get("type") == "function_call_output":
        if quiet:
            return Answer(tool="end_silently", arguments={})
        output = items[-1].get("output")
        if not isinstance(output, str):
            output = "\n".join(str(part.get("text", "")) for part in output or ())
        # The shell tool of the agent adds lines about the process.
        output = _PROCESS.split(output)[0].strip()
        call = next(
            (i for i in reversed(items) if i.get("type") == "function_call"), {}
        )
        if "# Turn o" in str(call.get("arguments")):
            return Answer(output)
        return Answer(f"The command gave:\n\n```\n{output}\n```")
    command = command_of(newest)
    if command is None and APPROVED in newest:
        # Do again what needed the access, as a real model does.
        command = next(filter(None, map(command_of, reversed(prompts))), None)
    if command is not None:
        return Answer(tool="shell", arguments={"command": command})
    return Answer(tool="end_silently", arguments={}) if quiet else Answer(HELP)


def response(body: Json, answer: Answer, number: int) -> Json:
    """The answer in the form of the Responses API."""
    if answer.tool:
        item: Json = {
            "id": f"fc_{number}",
            "type": "function_call",
            "call_id": f"call_{number}",
            "name": answer.tool,
            "arguments": json.dumps(answer.arguments),
            "status": "completed",
        }
    else:
        part = {"type": "output_text", "text": answer.text, "annotations": []}
        item = {
            "id": f"msg_{number}",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [part],
        }
    size = len(json.dumps(body["input"])) // 4
    return {
        "id": f"resp_{number}",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": body["model"],
        "output": [item],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": size,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 20,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": size + 20,
        },
    }


def events(whole: Json) -> Iterator[Json]:
    """The stream of a response."""
    start = {**whole, "status": "in_progress", "output": [], "usage": None}
    yield {"type": "response.created", "response": start}
    item = whole["output"][0]
    place = {"output_index": 0, "item_id": item["id"]}
    if "arguments" in item:
        first, kind = {**item, "arguments": ""}, "response.function_call_arguments"
        added, delta = {}, item["arguments"]
    else:
        first, kind = {**item, "content": []}, "response.output_text"
        added, delta = {"content_index": 0, "logprobs": []}, item["content"][0]["text"]
    yield {"type": "response.output_item.added", "output_index": 0, "item": first}
    yield {"type": f"{kind}.delta", **place, **added, "delta": delta}
    yield {"type": "response.output_item.done", "output_index": 0, "item": item}
    yield {"type": "response.completed", "response": whole}


class Model:
    def __init__(self) -> None:
        self._number = 0

    async def respond(self, request: web.Request) -> web.StreamResponse:
        given = request.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {DUMMY_KEY}".encode()):
            LOG.warning("refused a call with a real key")
            message = (
                "the scripted model takes no real key. Start the playground with the"
                " key in the environment"
            )
            return web.json_response({"error": {"message": message}}, status=401)
        body = await request.json()
        self._number += 1
        found = await self.answer(body)
        LOG.info("call %d: %s", self._number, found.tool or "a text")
        whole = response(body, found, self._number)
        if not body.get("stream"):
            return web.json_response(whole)
        stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await stream.prepare(request)
        for index, event in enumerate(events(whole)):
            data = json.dumps({**event, "sequence_number": index})
            await stream.write(f"event: {event['type']}\ndata: {data}\n\n".encode())
        return stream

    async def answer(self, body: Json) -> Answer:
        return decide(body)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_post("/v1/responses", Model().respond)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    # Only the network of the playground reaches this port.
    await web.TCPSite(runner, "0.0.0.0", 8000).start()  # noqa: S104
    await asyncio.Event().wait()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
    sys.exit(0)
