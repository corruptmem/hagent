"""Calls of the default agent to the channel of its machine.

The channel identifies the machine by its socket, so the calls carry no
key. ``docs/design-machine.md`` section 5 gives the paths.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx2

log = logging.getLogger(__name__)

SOCKET = "/run/hagent/hagent.sock"
# The wait between two attempts to declare the port: from 1 s to 30 s.
FIRST_WAIT = 1.0
LAST_WAIT = 30.0


def client(socket: str | None = None) -> httpx2.AsyncClient:
    """A client of the channel socket. The socket path comes from
    ``HAGENT_SOCKET`` (``/opt/hagent/env``)."""
    path = socket or os.environ.get("HAGENT_SOCKET", SOCKET)
    transport = httpx2.AsyncHTTPTransport(uds=path)
    return httpx2.AsyncClient(transport=transport, base_url="http://hagent", timeout=30)


async def facts(http: httpx2.AsyncClient) -> dict[str, Any]:
    """``GET /self``: the facts of this agent."""
    response = await http.get("/self")
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        msg = "GET /self did not return an object"
        raise TypeError(msg)
    return data


async def declare_port(
    http: httpx2.AsyncClient,
    name: str,
    port: int,
    *,
    mode: str = "agui",
    title: str = "Chat",
) -> dict[str, Any]:
    """``PUT /ports/<name>`` until the channel accepts it.

    The declaration is idempotent, so the agent sends it at each start.
    A refusal with a 4xx status stops the attempts: a retry cannot fix it.
    """
    body = {"port": port, "mode": mode, "title": title}
    wait = FIRST_WAIT
    while True:
        try:
            response = await http.put(f"/ports/{name}", json=body)
        except httpx2.TransportError as err:
            log.info("the channel does not answer yet (%s); retry in %.0f s", err, wait)
        else:
            if response.status_code in {200, 201}:
                data: dict[str, Any] = response.json()
                return data
            if 400 <= response.status_code < 500:  # noqa: PLR2004
                msg = f"the channel refused port {name}: {response.text}"
                raise RuntimeError(msg)
            log.info("the channel answered %s; retry in %.0f s", response, wait)
        await asyncio.sleep(wait)
        wait = min(wait * 2, LAST_WAIT)
