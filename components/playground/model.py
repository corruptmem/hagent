"""The scripted model of the playground: a model server with no model.

It speaks the Responses API and the Decisions API of OpenAI. The recorder sends the
calls of the agents here when the playground runs with no key (``recorder.py``). It has
a few fixed answers, so a chat costs nothing and a test gets the same result each time:

- a text with ``run: <command>`` makes the agent run this command in its shell. The
  answer then shows the output;
- ``turn on the kitchen light`` and ``turn off the kitchen light`` do that with
  hagent-cli. With no access to the light, the agent asks for it, and it does the
  work after the approval;
- ``small window: 6000 tokens`` gives the model this context window, as long as the text
  is in the context. A longer call then fails, as with a real model;
- ``block: <word>`` makes the model refuse each later call with ``<word>!`` in it;
- ``shrink: yes`` makes the model shorten its old results when its program asks for it.
  ``ignore: <command>`` makes it run this command then, and shorten nothing;
- each other text gets a short help text.

A command can hold ``{shutdown_id}``: the model puts in the ID of the item that it
reads, as a real model does with the notice of a planned stop.

A **decision call** asks typed questions about some values, and the answers are
probabilities. The scripted answers do not depend on the values: yes has 0.9, and the
first choice or the first level has 0.8.

The words work in a chat message, in a room and in the text of a wake. An agent that
nobody waits for ends its turn with no text, as a real model must do.

**This server runs commands that stand in a chat.** So it takes only the dummy key of
the playground. It refuses a call with any other key, and never prints one.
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
# The marks of a prompt that nobody waits for (agent_cli/prompts.py). Each mark of the
# agent here stands in ``AGENT_MARKS`` too.
QUIET = ("[Nobody waits", "[Another agent mentioned you", "[A room that you follow")
APPROVED = "[The operator decided on your request and can wait for the result"
# The computer had no time for a command (agent_cli/tools.py).
STALLED = "The computer stalled for some seconds, so this call failed."
MAX_STALLS = 3
CHECK = "Must the agent read the new messages now?"
_FRAME = re.compile(r"<data source=\"[^\"]*\">\n(.*?)\n</data>", re.DOTALL)
_RUN = re.compile(r"\brun: *(\S.*)")
SHUTDOWN_ID = "{shutdown_id}"
_SHUTDOWN = re.compile(r'"shutdown_id": *"([\w-]+)"')
_PROCESS = re.compile(r"^PID: \d+ ", re.MULTILINE)
_LIGHT = re.compile(r"\bturn (on|off) the kitchen lights?\b", re.IGNORECASE)

# The faults of a real model that the agent must survive (agent_cli/rescue.py).
_WINDOW = re.compile(r"\bsmall window: (\d+) tokens")
_BLOCK = re.compile(r"\bblock: (\w+)")
_IGNORE = re.compile(r"^ignore: (.+)$", re.MULTILINE)
# Each note of the attempt has it.
ATTEMPT = "When this happens again, this turn goes on in a new"
# The check of the repository looks for them in the source of the default agent.
AGENT_MARKS = (*QUIET, APPROVED, STALLED, CHECK, ATTEMPT)
SHRINK = """# Make the context smaller
jq '(.[:-1][].parts[] | select(.part_kind == "tool-return") | .content) = "(removed)"' \
  "$AGENTD_CONTEXT" > "$AGENTD_CONTEXT.draft" \
  && agent-cli context --largest 1 "$AGENTD_CONTEXT.draft" \
  && mv "$AGENTD_CONTEXT.draft" "$AGENTD_CONTEXT"
"""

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
            named = _SHUTDOWN.search(prompt)
            return found[1].strip().replace(SHUTDOWN_ID, named[1] if named else "")
        if found := _LIGHT.search(text):
            return light_command(found[1].lower())
    return None


def _content(item: Json) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content
    return "\n".join(str(part.get("text", "")) for part in content or ())


def _after(items: list[Json], quiet: bool) -> Answer:
    """The answer to the result of a command."""

    def output(item: Json) -> str:
        found = item.get("output")
        if isinstance(found, str):
            return found
        return "\n".join(str(part.get("text", "")) for part in found or ())

    calls = [i for i in items if i.get("type") == "function_call"]
    text = output(items[-1])
    stalls = [i for i in items if STALLED in output(i)]
    if STALLED in text and calls and len(stalls) <= MAX_STALLS:
        # The commands of the tests can run twice. A real model looks first.
        return Answer(tool="shell", arguments=json.loads(calls[-1]["arguments"]))
    if quiet:
        return Answer(tool="end_silently", arguments={})
    # The shell tool of the agent adds lines about the process.
    text = _PROCESS.split(text)[0].strip()
    if calls and "# Turn o" in str(calls[-1].get("arguments")):
        return Answer(text)
    return Answer(f"The command gave:\n\n```\n{text}\n```")


def fault_of(body: Json) -> Json | None:
    """The error for a call that is too long or has a blocked word."""
    text = "\n".join(_strings(body["input"]))
    size = len(text) // 4
    error = None
    if (found := _WINDOW.findall(text)) and size > int(found[-1]):
        message = f"Your input has {size} tokens. The context window is {found[-1]}."
        error = message, "context_length_exceeded"
    elif any(f"{word}!" in text for word in _BLOCK.findall(text)):
        error = "Invalid prompt: the text is against the usage policy", "invalid_prompt"
    if error is None:
        return None
    return {
        "error": {
            "type": "invalid_request_error",
            "message": error[0],
            "code": error[1],
        }
    }


def _attempt(items: list[Json]) -> str | None:
    """The command for a context that did not go through."""
    text = "\n".join(_strings(items))
    if found := _IGNORE.findall(text):
        return str(found[-1])
    calls = [i["arguments"] for i in items if i.get("type") == "function_call"]
    done = any(json.loads(call).get("command") == SHRINK for call in calls)
    return SHRINK if "shrink: yes" in text and not done else None


def decide(body: Json) -> Answer:
    """The answer to one model call."""
    items = body["input"]
    if isinstance(items, str):
        items = [{"role": "user", "content": items}]
    if items and _content(items[-1]).startswith("<meter>"):
        # The agent ends each call with it. It is no part of the talk.
        items = items[:-1]
    prompts = [_content(i) for i in items if i.get("role") == "user"]
    prompt = prompts[-1] if prompts else ""
    if CHECK in prompt:
        # The quick check of a room: only a message with a command is news.
        return Answer("yes" if command_of(prompt) else "no")
    # The newest inbox item can have more than one prompt.
    newest = next((p for p in reversed(prompts) if "[inbox item " in p), prompt)
    quiet = any(mark in newest for mark in QUIET)
    if ATTEMPT in prompt and (step := _attempt(items)):
        return Answer(tool="shell", arguments={"command": step})
    if items and items[-1].get("type") == "function_call_output":
        return _after(items, quiet)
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


def _chances(count: int) -> list[float]:
    """0.8 for the first one. The others share the rest."""
    if count == 1:
        return [1.0]
    return [0.8] + [round(0.2 / (count - 1), 4)] * (count - 1)


def answer_to(question: Json) -> Json:
    """The answer to one question of a decision call."""
    kind = question["type"]
    named = {"type": kind}
    if "name" in question:
        named["name"] = question["name"]
    if kind == "predicate":
        return {**named, "probability": 0.9}
    if kind == "choice":
        values = [c["value"] for c in question["choices"]]
        chances = [
            {"value": v, "probability": p}
            for v, p in zip(values, _chances(len(values)), strict=True)
        ]
        found = {"choice": values[0], "probabilities": chances}
    elif kind == "score":
        labels = [level["label"] for level in question["levels"]]
        chances = [
            {"value": n, "label": label, "probability": p}
            for n, (label, p) in enumerate(
                zip(labels, _chances(len(labels)), strict=True)
            )
        ]
        mean = sum(c["value"] * c["probability"] for c in chances)
        found = {"score": round(mean, 2), "probabilities": chances}
    else:
        raise ValueError(kind)
    return {**named, **found, "confidence": 0.8}


def decision(body: Json) -> Json:
    """The answer in the form of the Decisions API. Raise an error for a body with
    another form."""
    size = len(json.dumps([body["input"], body["questions"]])) // 4
    return {
        "model": body["model"],
        "answers": [answer_to(q) for q in body["questions"]],
        "usage": {
            "input_tokens": size,
            "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
            "output_tokens": 0,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": size,
        },
    }


class Model:
    def __init__(self) -> None:
        self._number = 0

    def add(self, app: web.Application) -> None:
        app.router.add_post("/v1/responses", self.respond)
        app.router.add_post("/v1/decisions", self.decide)

    @staticmethod
    def _refusal(request: web.Request) -> web.Response | None:
        """The answer to a call with a real key."""
        given = request.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {DUMMY_KEY}".encode()):
            LOG.warning("refused a call with a real key")
            message = (
                "the scripted model takes no real key. Start the playground with the"
                " key in the environment"
            )
            return web.json_response({"error": {"message": message}}, status=401)
        return None

    async def decide(self, request: web.Request) -> web.Response:
        if refusal := self._refusal(request):
            return refusal
        body = await request.json()
        self._number += 1
        LOG.info("call %d: a decision", self._number)
        try:
            return web.json_response(decision(body))
        except (AttributeError, KeyError, IndexError, TypeError, ValueError) as err:
            message = f"the questions have a fault: {type(err).__name__}: {err}"
            return web.json_response({"error": {"message": message}}, status=400)

    async def respond(self, request: web.Request) -> web.StreamResponse:
        if refusal := self._refusal(request):
            return refusal
        body = await request.json()
        self._number += 1
        if error := fault_of(body):
            LOG.info("call %d: refused, %s", self._number, error["error"]["code"])
            return web.json_response(error, status=400)
        found = decide(body)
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


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    app = web.Application(client_max_size=64 * 1024 * 1024)
    Model().add(app)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    # Only the network of the playground reaches this port.
    await web.TCPSite(runner, "0.0.0.0", 8000).start()  # noqa: S104
    await asyncio.Event().wait()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
    sys.exit(0)
