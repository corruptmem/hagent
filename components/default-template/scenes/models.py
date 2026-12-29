"""The model calls of the scenes: the addresses for the agents, the way to the provider,
and the cost with its limit. It has only the standard library.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import threading
from collections.abc import Iterator
from typing import Any

from hub import Handler, Hub, Tcp

# The host, the path and the variable with the key of each provider.
OPENAI = ("api.openai.com", "/v1", "OPENAI_API_KEY")
OPENROUTER = ("openrouter.ai", "/api/v1", "OPENROUTER_API_KEY")
ANTHROPIC = ("api.anthropic.com", "/v1", "ANTHROPIC_API_KEY")
MODEL_PATHS = ("/responses", "/chat/completions", "/messages")
# USD for a million tokens: input, cached input, cache write and output. A write for one
# hour costs 1.6 times the write for 5 minutes.
PRICES = {
    "openai/gpt-6-luna": (0.1, 0.01, 0.125, 0.5),
    "openai/gpt-6.1-terra": (1, 0.05, 1.25, 5),
    "openai/gpt-6.2-sol": (2, 0.1, 2.5, 10),
    "anthropic/claude-haiku-5-5": (0.1, 0.01, 0.125, 0.5),
    "anthropic/claude-sonnet-5-5": (2, 0.1, 2.5, 10),
    "anthropic/claude-opus-5-5": (4, 0.2, 5, 20),
}
HOUR_WRITE = 1.6
# The output tokens of a call that names no limit, when its answer has no usage.
OUTPUT_TOKENS = 32_000
# The ends of a line in a stream of events. Python knows more, and a text can have
# those.
LINE = re.compile(r"\r\n|\n|\r")
# A visible character of ASCII as a JSON escape.
ESCAPE = re.compile(r"\\+(?:u00([2-7][0-9a-f])|(/))", re.IGNORECASE)


def price_of(model: str) -> tuple[float, float, float, float] | None:
    found = [k for k in PRICES if k == model or k.partition("/")[2] == model]
    return PRICES[found[0]] if found else None


def cost_of(model: str, usage: dict[str, Any]) -> float:
    """The price of a call in USD."""
    price = price_of(model.removeprefix("openrouter/"))
    if price is None:
        return 0.0
    if "cache_read_input_tokens" in usage:  # Anthropic: three separate numbers.
        cached = usage["cache_read_input_tokens"] or 0
        whole = usage.get("cache_creation_input_tokens") or 0
        long = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
        written = whole + (HOUR_WRITE - 1) * long
        plain = usage.get("input_tokens") or 0
    else:
        details = usage.get("input_tokens_details") or usage.get(
            "prompt_tokens_details"
        )
        cached = (details or {}).get("cached_tokens") or 0
        written = (details or {}).get("cache_write_tokens") or 0
        plain = (usage.get("input_tokens") or usage.get("prompt_tokens") or 0) - cached
        plain -= written
    out = usage.get("output_tokens") or usage.get("completion_tokens") or 0
    parts = zip((plain, cached, written, out), price, strict=True)
    return sum(tokens * each for tokens, each in parts) / 1e6


def _count(value: Any) -> int | None:
    """A number of tokens. A provider can send any value."""
    good = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return value if good else None


def charge_of(call: dict[str, Any], size: int) -> float:
    """The price of a call that a provider took. Without its usage it is a high guess:
    else such a call would cost nothing, and the limit would not work. ``size`` is the
    length of the request, and a token has at least one byte."""
    usage = call["usage"]
    known = [
        next((n for k in names if (n := _count(usage.get(k))) is not None), None)
        for names in (
            ("input_tokens", "prompt_tokens"),
            ("output_tokens", "completion_tokens"),
        )
    ]
    if None not in known:
        try:
            return cost_of(call["model"], usage)
        except (TypeError, AttributeError):
            pass  # A detail has an odd form.
    price = price_of(call["model"].removeprefix("openrouter/"))
    if price is None:  # The handler refuses such a model.
        return 0.0
    plain, _, write, out = price
    names = ("max_output_tokens", "max_completion_tokens", "max_tokens")
    limits = [n for k in names if (n := _count(call["request"].get(k)))]
    most = max(limits, default=OUTPUT_TOKENS)
    return (size * max(plain, write * HOUR_WRITE) + most * out) / 1e6


def safe_error(status: int, data: bytes, key: str) -> bytes:
    """An error of a provider, for the agent, the console and the report. A provider can
    write the key into it. An answer that refuses a key can have a part of the key."""
    text = data.decode(errors="replace")
    plain = ESCAPE.sub(lambda m: m[2] or chr(int(m[1], 16)), text)
    if status not in {401, 403} and key not in text and key not in plain:
        return data
    message = f"the provider gave the status {status}; its text can have the key"
    return json.dumps({"error": {"message": message}}).encode()


class Spend:
    """The cost of all calls. An open call counts with the price of the largest one, so
    the calls that run at the same time do not pass the limit by much."""

    def __init__(self, limit: float) -> None:
        self.limit, self.spent, self.open, self.largest = limit, 0.0, 0, 0.01
        self.lock = threading.Lock()

    @property
    def over(self) -> bool:
        return self.spent + self.open * self.largest >= self.limit

    def start(self) -> bool:
        with self.lock:
            if self.over:
                return False
            self.open += 1
            return True

    def end(self, usd: float) -> None:
        with self.lock:
            self.open -= 1
            self.spent += usd
            self.largest = max(self.largest, usd)


def _events(raw: str) -> Iterator[dict[str, Any]]:
    """The events of a stream, or the one value of another answer."""
    lines = [x[5:] for x in LINE.split(raw) if x.startswith("data:")]
    for text in lines or [raw]:
        try:
            value = json.loads(text)
        except ValueError:
            continue  # The last line can be half here.
        if isinstance(value, dict):
            yield value


def read_answer(raw: str) -> tuple[dict[str, Any], str]:
    """The usage and the text of an answer, for the three APIs. The text has no
    reasoning. A stream of Anthropic starts with a part of the usage: without the rest,
    there is no usage."""
    usage: dict[str, Any] = {}
    kinds = set()
    deltas, whole = "", ""
    for event in _events(raw):
        body = event.get("response") or event.get("message") or event
        kinds.add(event.get("type"))
        usage |= body.get("usage") or {}
        delta = event.get("delta")
        if event.get("type") == "response.output_text.delta":
            deltas += str(delta)
        elif isinstance(delta, dict):
            deltas += delta.get("text") or ""
        for choice in event.get("choices") or ():
            deltas += (choice.get("delta") or {}).get("content") or ""
            whole += (choice.get("message") or {}).get("content") or ""
        # An answer with no stream. Anthropic has the parts of the text at the top.
        items = [i for i in body.get("output") or () if i.get("type") == "message"]
        for item in [*items, body] if raw.startswith("{") else ():
            parts = item.get("content")
            for part in parts if isinstance(parts, list) else ():
                whole += part.get("text") or ""
    if "message_start" in kinds and "message_delta" not in kinds:
        usage = {}
    return usage, deltas or whole


class Models(Tcp):
    """The model addresses of all agents: ``/agents/NAME/llm/...``."""

    def __init__(self, spend: Spend, fake: int | None) -> None:
        super().__init__(("127.0.0.1", 0), ModelHandler)
        self.hubs: dict[str, Hub] = {}
        self.spend, self.fake = spend, fake


class ModelHandler(Handler):
    """Sends a model call to its provider, and adds it to the calls of its agent."""

    server: Models

    def connect(self, host: str) -> http.client.HTTPConnection:
        if self.server.fake:
            return http.client.HTTPConnection("127.0.0.1", self.server.fake, timeout=60)
        return http.client.HTTPSConnection(host, timeout=600)

    def do_POST(self) -> None:  # noqa: N802 - the name of the base class
        raw = self.body()
        _, _, agent, rest = self.path.split("/", 3)
        hub = self.server.hubs.get(agent)
        if hub is None:
            self.fail(503, "the scene ended")
            return
        name, _, path = rest.removeprefix("llm/").partition("/v1")
        if name not in {"openai", "anthropic"} or path not in MODEL_PATHS:
            self.fail(404, "the scenes have no such model address")
            return
        body = json.loads(raw)
        call: dict[str, Any] = {
            "model": str(body.get("model")),
            "status": None,
            "request": body,
            "text": "",
            "usage": {},
            "usd": 0.0,
            "raw": bytearray(),
        }
        with hub.changed:
            hub.calls.append(call)
        if price_of(call["model"].removeprefix("openrouter/")) is None:
            # The agent names the model. Without a price, the limit would not work.
            call["status"] = 400
            message = f"no price for the model {call['model']}: add it to PRICES"
            call["raw"] += message.encode()
            self.fail(400, message)
            return
        if not self.server.spend.start():
            # The agent takes it as a spent budget: it waits and tries no more.
            call["status"] = 402
            self.fail(402, "daily budget of the scenes: the cost limit is reached")
            return
        taken = False
        try:
            taken = self.forward(call, name, path, raw)
        except BaseException:
            taken = True
            raise
        finally:
            usage: dict[str, Any] = {}
            text = ""
            # An odd form counts as an answer with no usage.
            with contextlib.suppress(Exception):
                usage, text = read_answer(call["raw"].decode(errors="replace"))
            with hub.changed:
                call |= {"usage": usage, "text": text}
                call["usd"] = charge_of(call, len(raw)) if taken else 0.0
            self.server.spend.end(call["usd"])

    def forward(self, call: dict[str, Any], name: str, path: str, raw: bytes) -> bool:
        """Send the call on. ``False``: the provider takes no money for it."""
        host, base, variable = ANTHROPIC if name == "anthropic" else OPENAI
        if call["model"].startswith("openrouter/"):
            host, base, variable = OPENROUTER
            model = call["model"].removeprefix("openrouter/")
            raw = json.dumps(call["request"] | {"model": model}).encode()
        key = "fake" if self.server.fake else os.environ.get(variable)
        if not key:
            call["status"] = 401
            message = f"{variable} is not set where you started the scenes"
            call["raw"] += message.encode()
            self.fail(401, message)
            return False
        headers = {"content-type": "application/json", "accept-encoding": "identity"}
        for each in ("accept", "anthropic-version", "anthropic-beta"):
            if value := self.headers.get(each):
                headers[each] = value
        if name == "anthropic":
            headers["x-api-key"] = key
        else:
            headers["authorization"] = f"Bearer {key}"
        connection = self.connect(host)
        sent = False
        try:
            connection.connect()
            sent = True
            connection.request("POST", f"{base}{path}", raw, headers)
            answer = connection.getresponse()
            call["status"] = answer.status
            if not 200 <= answer.status < 300:  # noqa: PLR2004 - a success
                data = safe_error(answer.status, answer.read(), key)
                call["raw"] += data
                self.send(answer.status, data)
                return False
            self.send_response(answer.status)
            kind = answer.headers.get("content-type", "application/json")
            self.send_header("content-type", kind)
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()
            while part := answer.read1(65536):
                call["raw"] += part
                self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except (OSError, http.client.HTTPException) as err:
            self.close_connection = True
            if call["status"] is None:
                call["status"] = 502
                call["raw"] += str(err).encode()
                self.fail(502, f"no connection to {host}: {err}")
        finally:
            connection.close()
        return sent
