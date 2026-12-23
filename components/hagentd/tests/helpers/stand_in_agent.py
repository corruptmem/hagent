"""A small agent for the tests of the app (TASK-261.2).

It knows only the channel API of ``docs/api.md``: the inbox, the messages, the
model paths and the trace path. It has no code of a real agent program, so a
test with it shows what the app promises to each program in a machine.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

# (method, path, JSON body, more headers) -> (status, body).
type Call = Callable[
    [str, str, Any, dict[str, str]], Awaitable[tuple[int, dict[str, Any]]]
]
# (span ID, parent span ID, name, attributes) for the trace export.
type Export = Callable[[str, str, str, str, dict[str, Any]], Awaitable[None]]


class ChannelRefusedError(Exception):
    """The channel answered with an error."""


@dataclass
class Turn:
    """The work on one inbox item."""

    agent: StandIn
    item: dict[str, Any]
    trace: str
    root: str
    spans: int = 0

    async def model(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        """One model call in a span of its own."""
        span = self._next()
        header = {"traceparent": f"00-{self.trace}-{span}-01"}
        status, reply = await self.agent.call("POST", path, body, header)
        await self.agent.export(self.trace, span, self.root, "chat", {})
        return status, reply

    async def step(self, text: str) -> str:
        """A step of the work, in the span of its tool call. Return its span."""
        span = self._next()
        header = {"traceparent": f"00-{self.trace}-{span}-01"}
        await self.agent.need(
            "POST", "/messages", {"kind": "step", "text": text}, header
        )
        await self.agent.export(self.trace, span, self.root, "execute_tool", {})
        return span

    async def answer(self, *parts: str) -> None:
        """The reply to the item. With more than one part, it is a draft that
        grows to the final text."""
        first, *rest = parts
        body = {"text": first, "draft": bool(rest), **self.reply()}
        message = await self.agent.need("POST", "/messages", body)
        path = f"/messages/{message['id']}"
        for number, part in enumerate(rest, 1):
            more = {"append": part, "final": number == len(rest)}
            await self.agent.need("PATCH", path, more)

    def reply(self) -> dict[str, str]:
        """The fields that link a message to the item."""
        return {"in_reply_to": self.item["id"], "started_by": self.item["id"]}

    def _next(self) -> str:
        self.spans += 1
        return f"{int(self.root, 16) + self.spans:016x}"


type Work = Callable[[Turn], Awaitable[Any]]


@dataclass
class StandIn:
    """``work`` gets each item by its kind. What it returns is the result of an
    ``invocation``; each other item gets an ack."""

    call: Call
    export: Export
    work: dict[str, Work]
    done: list[str] = field(default_factory=list)

    async def need(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        status, reply = await self.call(method, path, body, headers or {})
        if status >= 400:
            msg = f"{method} {path}: {status} {json.dumps(reply)}"
            raise ChannelRefusedError(msg)
        return reply

    async def run(self) -> None:
        """Work until the inbox is empty."""
        while items := (await self.need("GET", "/inbox?wait=0&limit=1"))["items"]:
            (item,) = items
            _, trace, parent, _ = item["traceparent"].split("-")
            turn = Turn(self, item, trace, f"{len(self.done) + 1:08x}{0:08x}")
            result = await self.work[item["kind"]](turn)
            await self.export(trace, turn.root, parent, "invoke_agent", {})
            if item["kind"] == "invocation":
                path = f"/inbox/{item['id']}/result"
                await self.need("POST", path, {"result": result})
            else:
                ended = await self.need("POST", "/inbox/ack", {"ids": [item["id"]]})
                assert not ended.get("refused"), ended
            self.done.append(item["id"])
