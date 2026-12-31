"""A fake provider API for the providers tests.

``FakeProviders`` is an ``httpx2.MockTransport`` handler. It answers each
request with a recorded fixture from ``tests/fixtures/providers/``. It keeps
every request, so that tests can check URLs, headers and bodies.

The fixtures are real responses, recorded on 2026-11-14 with redacted IDs:

- ``decision-*.json``: copied from ``docs/spikes/task-5/samples/``.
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
            )
        )
        key = f"{request.url.host}{request.url.path}"
        replies = self.routes.get(key)
        if not replies:
            return httpx2.Response(404, json={"error": f"no route {key}"})
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if reply.gate is not None:
            await reply.gate.wait()
        response = self._response(reply)
        if reply.headers:
            response.headers.update(reply.headers)
        return response

    @staticmethod
    def _response(reply: Reply) -> httpx2.Response:
        if reply.fixture is not None:
            body = fixture(reply.fixture)["response"]
            return httpx2.Response(reply.status, json=body)
        if reply.text is not None:
            return httpx2.Response(reply.status, text=reply.text)
        return httpx2.Response(reply.status, json=reply.json_body)


def _sse(data: Any, event: str | None = None) -> str:
    head = f"event: {event}\n" if event else ""
    return f"{head}data: {json.dumps(data)}\n\n"


def sse_from_json(body: dict[str, Any]) -> str:
    """The events that OpenAI streams for ``body``, a whole Responses reply."""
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
