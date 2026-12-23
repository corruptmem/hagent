"""A fake provider API for the providers tests.

``FakeProviders`` is an ``httpx2.MockTransport`` handler. It answers each
request with a recorded fixture from ``tests/fixtures/providers/``. It keeps
every request, so that tests can check URLs, headers and bodies.

The fixtures are real responses, recorded on 2026-11-14 with redacted IDs:

- ``chat-*.json`` and ``embeddings-*.json``: ``docs/spikes/task-9/record_fixtures.py``.
- ``decision-*.json``: copied from ``docs/spikes/task-5/samples/``.

The chat models send streamed requests (TASK-76). When a request has
``"stream": true`` and its reply is a JSON body with status 200, the fake
sends the same response as server-sent events (``sse_from_json``): the
events that the provider sends for that response, with the usage in the
last event.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from hagent_app.providers import ChoiceQuestion, Level, ScoreQuestion, YesNoQuestion

FIXTURES = Path(__file__).parent.parent / "fixtures" / "providers"

OPENAI_BASE = "https://api.openai.test/v1"
OPENROUTER_BASE = "https://openrouter.test/api/v1"
# The Anthropic SDK adds ``/v1/messages`` (TASK-195).
ANTHROPIC_BASE = "https://api.anthropic.test"
BASE_URLS = {
    "openai": OPENAI_BASE,
    "openrouter": OPENROUTER_BASE,
    "anthropic": ANTHROPIC_BASE,
}


def fixture(name: str) -> dict[str, Any]:
    """Load ``tests/fixtures/providers/<name>.json``."""
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text())
    return data


@dataclass
class Seen:
    """One request that the fake received."""

    method: str
    url: str
    headers: dict[str, str]
    body: Any
    # The ``timeout`` extension of the request (connect, read, write, pool).
    timeout: dict[str, Any] | None = None


@dataclass
class Reply:
    """A response. ``fixture`` names a fixture file. ``gate`` delays it."""

    fixture: str | None = None
    status: int = 200
    json_body: Any = None
    text: str | None = None
    gate: asyncio.Event | None = None
    # Extra response headers, for example ``x-request-id``.
    headers: dict[str, str] | None = None


@dataclass
class FakeProviders:
    """Routes ``(host part, path)`` to replies, and records requests."""

    routes: dict[str, list[Reply]] = field(default_factory=dict)
    seen: list[Seen] = field(default_factory=list)

    def reply(self, path: str, *replies: Reply) -> None:
        """Queue replies for ``path``. The last reply repeats."""
        self.routes[path] = list(replies)

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self._handle)

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=self.transport())

    async def _handle(self, request: httpx2.Request) -> httpx2.Response:
        body: Any = None
        if request.content:
            body = json.loads(request.content)
        self.seen.append(
            Seen(
                request.method,
                str(request.url),
                dict(request.headers),
                body,
                request.extensions.get("timeout"),
            )
        )
        key = f"{request.url.host}{request.url.path}"
        replies = self.routes.get(key)
        if not replies:
            return httpx2.Response(404, json={"error": f"no route {key}"})
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if reply.gate is not None:
            await reply.gate.wait()
        streamed = isinstance(body, dict) and body.get("stream") is True
        response = self._response(reply, streamed=streamed)
        if reply.headers:
            response.headers.update(reply.headers)
        return response

    @staticmethod
    def _response(reply: Reply, *, streamed: bool) -> httpx2.Response:
        if reply.fixture is not None:
            data = fixture(reply.fixture)
            if "response" in data:
                return _json_reply(reply.status, data["response"], streamed=streamed)
            return sse_reply(data["response_text"], reply.status)
        if reply.text is not None:
            return httpx2.Response(reply.status, text=reply.text)
        return _json_reply(reply.status, reply.json_body, streamed=streamed)


def sse_reply(text: str, status: int = 200) -> httpx2.Response:
    """A ``text/event-stream`` response with ``text`` as its body."""
    return httpx2.Response(
        status, content=text.encode(), headers={"content-type": "text/event-stream"}
    )


def _json_reply(status: int, body: Any, *, streamed: bool) -> httpx2.Response:
    if streamed and status == 200 and isinstance(body, dict):
        converted = sse_from_json(body)
        if converted is not None:
            return sse_reply(converted)
    return httpx2.Response(status, json=body)


def _sse(data: Any, event: str | None = None) -> str:
    head = f"event: {event}\n" if event else ""
    return f"{head}data: {json.dumps(data)}\n\n"


def sse_from_json(body: dict[str, Any]) -> str | None:
    """The server-sent events of a chat response, or ``None`` for another body.

    A Responses API body (``"object": "response"``) gives the event sequence
    of OpenAI. A chat completion gives the chunks of OpenRouter, with the
    usage (and the OpenRouter cost) in the last chunk.
    """
    if body.get("object") == "response":
        return _responses_sse(body)
    if body.get("object") == "chat.completion":
        return _chat_sse(body)
    if body.get("type") == "message":
        return _anthropic_sse(body)
    return None


def _anthropic_sse(body: dict[str, Any]) -> str:
    """The events of an Anthropic Messages response (TASK-195): each block
    starts in full, but a text block and a tool call send their text and
    their input in one delta. The usage comes in ``message_start`` and
    ``message_delta``."""
    usage = dict(body["usage"])
    start = {**body, "content": [], "stop_reason": None, "usage": usage}
    events: list[tuple[str, dict[str, Any]]] = [
        ("message_start", {"type": "message_start", "message": start})
    ]
    for index, block in enumerate(body["content"]):
        first = dict(block)
        delta: dict[str, Any] | None = None
        if block["type"] == "text":
            first["text"] = ""
            delta = {"type": "text_delta", "text": block["text"]}
        elif block["type"] == "tool_use":
            first["input"] = {}
            delta = {
                "type": "input_json_delta",
                "partial_json": json.dumps(block["input"]),
            }
        events.append(
            (
                "content_block_start",
                {"type": "content_block_start", "index": index, "content_block": first},
            )
        )
        if delta is not None:
            events.append(
                (
                    "content_block_delta",
                    {"type": "content_block_delta", "index": index, "delta": delta},
                )
            )
        events.append(
            ("content_block_stop", {"type": "content_block_stop", "index": index})
        )
    events.append(
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": body["stop_reason"], "stop_sequence": None},
                "usage": {"output_tokens": usage["output_tokens"]},
            },
        )
    )
    events.append(("message_stop", {"type": "message_stop"}))
    return "".join(_sse(data, name) for name, data in events)


def _responses_sse(body: dict[str, Any]) -> str:
    events: list[dict[str, Any]] = []

    def add(kind: str, **fields: Any) -> None:
        events.append({"type": kind, **fields, "sequence_number": len(events)})

    start = {**body, "status": "in_progress", "output": [], "usage": None}
    add("response.created", response=start)
    add("response.in_progress", response=start)
    for index, item in enumerate(body.get("output", [])):
        _responses_item(add, index, item)
    add("response.completed", response=body)
    return "".join(_sse(event, event["type"]) for event in events)


def _responses_item(add: Any, index: int, item: dict[str, Any]) -> None:
    kind = item.get("type")
    item_id = item.get("id")
    if kind == "message":
        add(
            "response.output_item.added",
            item={**item, "status": "in_progress", "content": []},
            output_index=index,
        )
        for part_index, part in enumerate(item.get("content", [])):
            if part.get("type") != "output_text":
                continue
            text = part.get("text", "")
            add(
                "response.output_text.delta",
                item_id=item_id,
                output_index=index,
                content_index=part_index,
                delta=text,
                logprobs=[],
            )
            add(
                "response.output_text.done",
                item_id=item_id,
                output_index=index,
                content_index=part_index,
                text=text,
                logprobs=[],
            )
    elif kind == "reasoning":
        add(
            "response.output_item.added",
            item={**item, "summary": [], "encrypted_content": None},
            output_index=index,
        )
        for summary_index, summary in enumerate(item.get("summary") or []):
            add(
                "response.reasoning_summary_part.added",
                item_id=item_id,
                output_index=index,
                summary_index=summary_index,
                part={"type": "summary_text", "text": ""},
            )
            add(
                "response.reasoning_summary_text.delta",
                item_id=item_id,
                output_index=index,
                summary_index=summary_index,
                delta=summary.get("text", ""),
            )
    elif kind == "function_call":
        add(
            "response.output_item.added",
            item={**item, "arguments": "", "status": "in_progress"},
            output_index=index,
        )
        add(
            "response.function_call_arguments.delta",
            item_id=item_id,
            output_index=index,
            delta=item.get("arguments", ""),
        )
        add(
            "response.function_call_arguments.done",
            item_id=item_id,
            output_index=index,
            arguments=item.get("arguments", ""),
        )
    else:
        add("response.output_item.added", item=item, output_index=index)
    add("response.output_item.done", item=item, output_index=index)


_CHUNK_KEYS = ("id", "created", "model", "provider", "system_fingerprint")


def _chat_sse(body: dict[str, Any]) -> str:
    head = {key: body[key] for key in _CHUNK_KEYS if key in body}
    head["object"] = "chat.completion.chunk"
    chunks: list[dict[str, Any]] = []
    finals: list[dict[str, Any]] = []
    for choice in body.get("choices", []):
        message = dict(choice.get("message") or {})
        calls = message.pop("tool_calls", None)
        delta = {key: value for key, value in message.items() if value is not None}
        if calls:
            delta["tool_calls"] = [{**call, "index": n} for n, call in enumerate(calls)]
        index = choice.get("index", 0)
        chunks.append(
            {
                **head,
                "choices": [{"index": index, "delta": delta, "finish_reason": None}],
            }
        )
        finals.append(
            {
                "index": index,
                "delta": {},
                "finish_reason": choice.get("finish_reason"),
                "native_finish_reason": choice.get("native_finish_reason"),
            }
        )
    last: dict[str, Any] = {**head, "choices": finals}
    if "service_tier" in body:
        last["service_tier"] = body["service_tier"]
    if body.get("usage") is not None:
        last["usage"] = body["usage"]
    chunks.append(last)
    return "".join(_sse(chunk) for chunk in chunks) + "data: [DONE]\n\n"


def route(provider: str, path: str) -> str:
    """The route key for ``path`` below the base URL of ``provider``."""
    url = httpx2.URL(BASE_URLS[provider] + path)
    return f"{url.host}{url.path}"


def openrouter_alpha(path: str) -> str:
    """The route key for an OpenRouter ``/api/alpha`` path."""
    return f"openrouter.test/api/alpha{path}"


# The last four characters are not hex digits: a test looks for them in text
# that can hold a random hex ID.
OPENAI_KEY = "sk-test-openai-SENTINEL-KEY1"
OPENROUTER_KEY = "sk-or-test-SENTINEL-KEY2"


def provider_options(**extra: Any) -> dict[str, Any]:
    """A ``providers`` options section with test keys and fake base URLs."""
    options: dict[str, Any] = {
        "openai_api_key": OPENAI_KEY,
        "openrouter_api_key": OPENROUTER_KEY,
        "base_urls": dict(BASE_URLS),
        "refresh_openrouter_prices": False,
    }
    options.update(extra)
    return options


# The values and questions of the recorded decision requests.
VALUES = {
    "sensor": "living room temperature",
    "value_c": 17.2,
    "target_c": 21.0,
    "occupied": True,
    "window_open": False,
    "time": "07:10",
}
QUESTIONS = (
    YesNoQuestion(
        "should_heat",
        "Should the heating turn on now?",
        yes="The room is occupied, below target and no window is open.",
        no="Heating would waste energy or is not needed.",
    ),
    ChoiceQuestion(
        "mode",
        "Which heating mode fits best?",
        {
            "comfort": "Occupied room, well below target.",
            "eco": "Small gap to target, or nobody is home.",
            "off": "No heating needed.",
        },
    ),
    ScoreQuestion(
        "urgency",
        "How urgent is heating?",
        [
            Level("low", "At or near target."),
            Level("medium", "A few degrees below target."),
            Level("high", "Far below target and occupied."),
        ],
    ),
)
