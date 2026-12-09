"""The channel server of the machine harness (design-machine sections 3
to 5).

Each machine has one host endpoint: a UNIX socket in its own host
directory. The server knows the agent from the socket that accepted the
connection. No header, token, path or body field names the agent.

This module holds the skeleton: the routing, the error model of section
4, the runaway limits of the channel and ``GET /self``. The other paths
belong to later tasks. They answer 501 in the hagent error shape.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aiohttp import web

from hagent_app.http.errors import json_response

_LOG = logging.getLogger(__name__)

CHANNEL_VERSION = 1
# Runaway limits of section 6.
MAX_BODY_BYTES = 32 * 1024 * 1024
MAX_OPEN_REQUESTS = 256

# The paths of later tasks, by prefix.
LATER_PATHS: tuple[tuple[str, str], ...] = (
    ("/llm/", "TASK-210.4"),
    ("/ha/", "TASK-210.4"),
    ("/outputs", "TASK-210.4"),
    ("/self/scope", "TASK-210.4"),
    ("/ui/", "TASK-210.5"),
    ("/agents", "TASK-210.6"),
    ("/a2a/", "TASK-210.6"),
    ("/ports", "TASK-210.6"),
    ("/versions", "TASK-210.7"),
    ("/backup", "TASK-210.7"),
)

# The codes of section 4.2 that the channel uses so far, with their HTTP
# status. The surface refusals carry ``x-should-retry: false``.
STATUS: Mapping[str, int] = {
    "bad_request": 400,
    "not_found": 404,
    "not_supported": 404,
    "scope_denied": 403,
    "model_not_allowed": 403,
    "budget_spent": 402,
    "rate_limited": 429,
    "too_large": 413,
    "upstream_error": 502,
    "ha_unavailable": 503,
}
NO_RETRY = frozenset(
    {"scope_denied", "model_not_allowed", "budget_spent", "too_large", "not_supported"}
)


@dataclass
class _Count:
    """The open requests of one channel."""

    value: int = 0


AGENT = web.AppKey("agent_id", str)
OPEN = web.AppKey("open", _Count)

type Facts = Callable[[str], Awaitable[dict[str, Any] | None]]


def channel_error(
    code: str,
    message: str,
    *,
    status: int | None = None,
    retry_after: float | None = None,
) -> web.Response:
    """A hagent error response (section 4.1)."""
    response = json_response(
        {"error": {"code": code, "message": message, "retry_after": retry_after}},
        status=status or STATUS.get(code, 400),
    )
    if code in NO_RETRY or response.status >= 500:  # noqa: PLR2004
        # The SDKs retry each status of 500 or above unless told not to.
        # This also covers faults that can pass, such as ha_unavailable
        # (503). That is intended: the SDK retries in a tight loop, and the
        # agent code decides when to try again (design-machine section 5).
        response.headers["x-should-retry"] = "false"
    if retry_after is not None:
        response.headers["retry-after"] = str(int(retry_after))
        response.headers["retry-after-ms"] = str(int(retry_after * 1000))
    return response


@dataclass
class _Site:
    runner: web.AppRunner
    path: Path


class ChannelServer:
    """The channel server: one HTTP site on one UNIX socket per machine.

    ``facts`` returns the facts of ``GET /self`` for an agent ID, or
    ``None`` when the agent does not exist.
    """

    def __init__(self, facts: Facts) -> None:
        self._facts = facts
        self._sites: dict[str, _Site] = {}
        # Two opens for one agent must not both pass the check: the second
        # would unlink the socket of the first and leak its runner.
        self._open_lock = asyncio.Lock()

    def is_open(self, agent_id: str) -> bool:
        return agent_id in self._sites

    async def open(self, agent_id: str, path: Path, owner: int | None) -> None:
        """Serve the channel of ``agent_id`` on the socket ``path``. Replace
        only the socket file, never the directory (the bind mount of the
        machine keeps the directory inode). ``owner`` is the host user ID
        that maps to root in the machine, or ``None``."""
        async with self._open_lock:
            if agent_id not in self._sites:
                await self._open(agent_id, path, owner)

    async def _open(self, agent_id: str, path: Path, owner: int | None) -> None:
        app = web.Application(
            client_max_size=MAX_BODY_BYTES,
            middlewares=[self._middleware],
        )
        app[AGENT] = agent_id
        app[OPEN] = _Count()
        app.router.add_get("/self", self._self)
        app.router.add_route("*", "/{tail:.*}", self._other)
        runner = web.AppRunner(app, access_log=None, handle_signals=False)
        await runner.setup()
        path.unlink(missing_ok=True)  # noqa: ASYNC240 - one local unlink
        site = web.UnixSite(runner, str(path))
        await site.start()
        # Mode 0666: root in the machine connects also when the owner does
        # not map. The directory (0700, owned by root in the machine) keeps
        # each other host user except root away from the socket.
        os.chmod(path, 0o666)  # noqa: PTH101, S103 - section 3.1
        if owner is not None:
            try:
                os.chown(path, owner, owner)
            except OSError as err:
                _LOG.warning(
                    "cannot give the channel socket %s to %d: %s", path, owner, err
                )
        self._sites[agent_id] = _Site(runner, path)
        _LOG.info("channel of agent %s open on %s", agent_id, path)

    async def close(self, agent_id: str) -> None:
        site = self._sites.pop(agent_id, None)
        if site is None:
            return
        await site.runner.cleanup()
        site.path.unlink(missing_ok=True)

    async def close_all(self) -> None:
        for agent_id in list(self._sites):
            await self.close(agent_id)

    # --------------------------------------------------------- handlers

    @web.middleware
    async def _middleware(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        app = request.app
        record = uuid.uuid4().hex
        count = app[OPEN]
        if count.value >= MAX_OPEN_REQUESTS:
            response: web.StreamResponse = channel_error(
                "rate_limited", "too many open channel requests", retry_after=1
            )
        else:
            count.value += 1
            try:
                response = await handler(request)
            except web.HTTPRequestEntityTooLarge:
                response = channel_error("too_large", "the request body is too large")
            except web.HTTPException as err:
                response = channel_error(
                    "bad_request", err.reason or "bad request", status=err.status
                )
            except Exception:
                _LOG.exception("channel request %s failed", record)
                response = channel_error("upstream_error", "the channel failed")
            finally:
                count.value -= 1
        if not response.prepared:
            response.headers["Hagent-Request"] = record
        return response

    async def _self(self, request: web.Request) -> web.Response:
        agent_id = request.app[AGENT]
        facts = await self._facts(agent_id)
        if facts is None:
            return channel_error("not_found", "the agent does not exist")
        return json_response(
            {"agent_id": agent_id, "channel_version": CHANNEL_VERSION, **facts}
        )

    async def _other(self, request: web.Request) -> web.Response:
        path = request.path
        for prefix, task in LATER_PATHS:
            if path == prefix.rstrip("/") or path.startswith(prefix):
                return channel_error(
                    "not_supported",
                    f"{path} is not built yet ({task})",
                    status=501,
                )
        return channel_error("not_supported", f"{path} is not a channel path")
