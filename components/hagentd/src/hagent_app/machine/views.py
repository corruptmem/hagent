"""The MCP Apps view of a chat message (TASK-317, design-machine section
5.7.2).

A message names the ``mcp`` port of its agent and a tool, or a resource. At
the post, the app calls the tool and reads the page one time, so the agent
hears of a fault at once. The app stores the input, the result and the names
of the tools that the page can call. It does not store the page: the chat
reads the present page from the machine each time.

A call of the page goes only to the ``mcp`` port of the agent of the message.
The page has no other way out (``origins.py``).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from collections import deque
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from hagent_app import json_text
from hagent_app.machine.endpoint import EndpointBusyError, EndpointError

if TYPE_CHECKING:
    from hagent_app.machine.endpoint import Endpoints
    from hagent_app.machine.messages import Messages

MAX_HTML = 2 * 1024 * 1024
MAX_INPUT = 64 * 1024
MAX_RESULT = 256 * 1024
MAX_CALL = 64 * 1024
MAX_ANSWER = 1024 * 1024
CALLS_PER_MINUTE = 60
MAX_TOOLS = 50
MAX_NAME = 128
MAX_URI = 500
MIN_HEIGHT, DEFAULT_HEIGHT, MAX_HEIGHT = 120, 360, 640
# The agent waits for its post, so the check has an end.
CHECK_SECONDS = 20.0
MIME = "text/html;profile=mcp-app"

type Object = dict[str, Any]


class ViewError(Exception):
    """A refusal, or the reason why the page does not show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _bad(message: str) -> ViewError:
    return ViewError("bad_request", message)


def _size(value: Any) -> int:
    return len(json_text.dumps(value).encode())


def _bounded(value: Any, limit: int, name: str) -> None:
    if _size(value) > limit:
        msg = f"{name} is larger than {limit // 1024} KiB"
        raise ViewError("too_large", msg)


def _word(raw: Mapping[str, Any], key: str, limit: int) -> str | None:
    value = raw.get(key)
    if value is not None and (
        not isinstance(value, str) or not 0 < len(value) <= limit
    ):
        msg = f"view.{key} must be a text of 1 to {limit} characters"
        raise _bad(msg)
    return value


def checked(raw: Any) -> Object:
    """The shape of the field ``view`` of a post."""
    if not isinstance(raw, dict) or raw.keys() - {
        "port",
        "tool",
        "uri",
        "input",
        "height",
    }:
        msg = "view takes port, tool or uri, input and height"
        raise _bad(msg)
    port, tool = _word(raw, "port", 32), _word(raw, "tool", MAX_NAME)
    uri = _word(raw, "uri", MAX_URI)
    if (tool is None) == (uri is None):
        msg = "view needs tool or uri, and not both"
        raise _bad(msg)
    if uri is not None and not uri.startswith("ui://"):
        msg = "view.uri must start with ui://"
        raise _bad(msg)
    args = raw.get("input", {})
    if not isinstance(args, dict):
        msg = "view.input must be an object"
        raise _bad(msg)
    _bounded(args, MAX_INPUT, "view.input")
    height = raw.get("height", DEFAULT_HEIGHT)
    if type(height) is not int or not MIN_HEIGHT <= height <= MAX_HEIGHT:
        msg = f"view.height must be {MIN_HEIGHT} to {MAX_HEIGHT}"
        raise _bad(msg)
    return {"port": port, "tool": tool, "uri": uri, "input": args, "height": height}


def _ui(tool: Mapping[str, Any]) -> tuple[str | None, bool]:
    """The page of a tool, and if a page can call the tool."""
    meta = tool.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    ui = meta.get("ui")
    ui = ui if isinstance(ui, dict) else {}
    uri = ui.get("resourceUri") or meta.get("ui/resourceUri")
    seen = ui.get("visibility", ["model", "app"])
    return (
        uri if isinstance(uri, str) else None,
        isinstance(seen, list) and "app" in seen,
    )


def html_of(result: Any) -> str:
    """The page of a ``resources/read`` result."""
    contents = result.get("contents") if isinstance(result, dict) else None
    for item in contents if isinstance(contents, list) else []:
        if not isinstance(item, dict):
            continue
        mime = str(item.get("mimeType", "")).replace(" ", "").lower()
        if mime != MIME:
            msg = f"the resource needs the mimeType {MIME}"
            raise ViewError("page_gone", msg)
        text, blob = item.get("text"), item.get("blob")
        if isinstance(blob, str):
            try:
                text = base64.b64decode(blob, validate=True).decode()
            except binascii.Error, UnicodeDecodeError:
                text = None
        if isinstance(text, str) and text.strip():
            if len(text.encode(errors="replace")) > MAX_HTML:
                msg = f"the page is larger than {MAX_HTML // 1024} KiB"
                raise ViewError("too_large", msg)
            if "srcdoc" in text.lower():
                # The proxy page shows no such page (``origins.py``).
                msg = "the page must not contain srcdoc: a view cannot have frames"
                raise _bad(msg)
            return text
    msg = "the resource has no page"
    raise ViewError("page_gone", msg)


class Views:
    """The views of the messages of all machine agents."""

    def __init__(
        self, endpoints: Endpoints, stored: Callable[[], Messages | None]
    ) -> None:
        self._endpoints = endpoints
        self._messages = stored
        self._calls: dict[str, deque[datetime]] = {}
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)

    # ------------------------------------------------------------ the post

    async def prepare(self, agent_id: str, raw: Any) -> str:
        """Check the view of a post against the server. Return the JSON that
        the app stores with the message."""
        view = checked(raw)
        try:
            async with asyncio.timeout(CHECK_SECONDS):
                found = await self._prepare(agent_id, view)
        except ViewError as err:
            # The codes of the chat are not codes of the channel.
            code = err.code if err.code == "too_large" else "bad_request"
            raise ViewError(code, f"view: {err.message}") from None
        except TimeoutError:
            msg = f"view: the server gave no answer in {CHECK_SECONDS:g} seconds"
            raise _bad(msg) from None
        return json_text.dumps(found)

    async def _prepare(self, agent_id: str, view: Object) -> Object:
        port = await self._endpoints.declared(agent_id, "mcp")
        if port is None or view["port"] not in (None, port.name):
            msg = (
                "no mcp port of this name; declare one with hagent-cli port set"
                " NAME --port N --mode mcp --path /mcp"
            )
            raise _bad(msg)
        tools = await self._tools(agent_id, optional=view["tool"] is None)
        uri, result = view["uri"], None
        if view["tool"] is not None:
            tool = next((t for t in tools if t.get("name") == view["tool"]), None)
            if tool is None:
                msg = f"the server has no tool {view['tool']!r}"
                raise _bad(msg)
            uri = _ui(tool)[0]
            if uri is None or not uri.startswith("ui://") or len(uri) > MAX_URI:
                msg = f"the tool {view['tool']!r} has no ui:// _meta.ui.resourceUri"
                raise _bad(msg)
            result = await self._ask(
                agent_id,
                "tools/call",
                {"name": view["tool"], "arguments": view["input"]},
            )
            if not isinstance(result, dict) or result.get("isError"):
                msg = f"the tool failed: {json_text.dumps(result)[:500]}"
                raise _bad(msg)
            _bounded(result, MAX_RESULT, "the result of the tool")
        html_of(await self._ask(agent_id, "resources/read", {"uri": uri}))
        return {
            **view,
            "port": port.name,
            "uri": uri,
            "result": result,
            "tools": [
                t["name"]
                for t in tools
                if _ui(t)[1]
                and isinstance(t.get("name"), str)
                and len(t["name"]) <= MAX_NAME
            ][:MAX_TOOLS],
        }

    async def _tools(self, agent_id: str, *, optional: bool) -> list[Object]:
        try:
            listed = await self._ask(agent_id, "tools/list", {})
        except ViewError:
            # A server of resources only.
            if optional:
                return []
            raise
        tools = listed.get("tools") if isinstance(listed, dict) else None
        if not isinstance(tools, list):
            raise ViewError("no_answer", "tools/list of the server gave no list tools")
        return [t for t in tools if isinstance(t, dict)]

    async def _ask(self, agent_id: str, method: str, params: Object) -> Any:
        try:
            return await self._endpoints.mcp(agent_id, method, params)
        except EndpointBusyError as err:
            raise ViewError("busy", str(err)) from err
        except EndpointError as err:
            raise ViewError("no_answer", str(err)) from err

    # ------------------------------------------------------------ the chat

    async def _view(self, agent_id: str, message_id: str, *, enabled: bool) -> Object:
        """The view of a message of this agent, when its port can answer."""
        stored = self._messages()
        view = None if stored is None else await stored.view(agent_id, message_id)
        if view is None:
            raise ViewError("not_found", "no view on this message")
        if not enabled:
            raise ViewError("agent_off", "the agent is turned off")
        port = await self._endpoints.declared(agent_id, "mcp")
        if port is None or port.name != view["port"]:
            raise ViewError("port_gone", "the agent has no such port now")
        if await self._endpoints.target(agent_id, "mcp") is None:
            raise ViewError("machine_off", "the machine does not run")
        return view

    async def open(self, agent_id: str, message_id: str, *, enabled: bool) -> Object:
        """The present page with the stored input and result."""
        view = await self._view(agent_id, message_id, enabled=enabled)
        html = html_of(
            await self._ask(agent_id, "resources/read", {"uri": view["uri"]})
        )
        return {
            "html": html,
            "tool": view["tool"],
            "input": view["input"],
            "result": view["result"],
        }

    async def call(
        self, agent_id: str, message_id: str, body: Any, *, enabled: bool
    ) -> Any:
        """One request of the page. It reaches only the server of the agent."""
        method, params = _request(body)
        view = await self._view(agent_id, message_id, enabled=enabled)
        if method == "tools/call" and params["name"] not in view["tools"]:
            raise ViewError("forbidden", "the view cannot call this tool")
        now = self.now()
        times = self._calls.setdefault(agent_id, deque())
        while times and times[0] <= now - timedelta(minutes=1):
            times.popleft()
        if len(times) >= CALLS_PER_MINUTE:
            raise ViewError("rate_limited", "too many calls of views in one minute")
        times.append(now)
        result = await self._ask(agent_id, method, params)
        _bounded(result, MAX_ANSWER, "the answer")
        return result


def _request(body: Any) -> tuple[str, Object]:
    """The method and only the known parameters."""
    if not isinstance(body, dict) or not isinstance(body.get("params"), dict):
        msg = "send method and params"
        raise _bad(msg)
    method, params = body.get("method"), body["params"]
    _bounded(params, MAX_CALL, "the call")
    if method == "tools/call":
        args = params.get("arguments") or {}
        if not isinstance(params.get("name"), str) or not isinstance(args, dict):
            msg = "tools/call needs name and arguments"
            raise _bad(msg)
        return method, {"name": params["name"], "arguments": args}
    if method == "resources/read":
        if not isinstance(params.get("uri"), str):
            msg = "resources/read needs uri"
            raise _bad(msg)
        return method, {"uri": params["uri"]}
    msg = "method must be tools/call or resources/read"
    raise _bad(msg)


def summary(stored: str) -> Object:
    """The part of a view that each reader of the message gets."""
    view = json.loads(stored)
    return {k: view[k] for k in ("port", "tool", "uri", "height")}
