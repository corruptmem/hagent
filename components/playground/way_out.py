"""The only way out of the playground: a proxy to the model providers.

It runs only with a real key (``compose.yaml``, profile ``real``). It takes only the
HTTP method CONNECT, only for the three hosts below, and only when the address of the
host is on the internet. So also a wrong answer of a name server leads to no computer
of the home. The connection is encrypted from the recorder to the provider: this
program sees no key.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket

from door import copy

LOG = logging.getLogger("playground.way_out")
HOSTS = ("api.openai.com", "api.anthropic.com", "openrouter.ai")
PORT = 3128


async def public_address(host: str) -> str:
    """An address of the host on the internet, or an ``OSError``."""
    loop = asyncio.get_running_loop()
    found = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for *_, place in found:
        if ipaddress.ip_address(place[0]).is_global:
            return str(place[0])
    msg = f"{host} has no public address"
    raise OSError(msg)


def permitted(line: bytes) -> str | None:
    """The host of a CONNECT line, or None for each other request."""
    for host in HOSTS:
        if line.startswith(f"CONNECT {host}:443 HTTP/1.".encode()):
            return host
    return None


async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.closing(writer), contextlib.suppress(OSError):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        except TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError:
            return
        host = permitted(head)
        if host is None:
            LOG.warning("refused a request that is not for a model provider")
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        try:
            address = await public_address(host)
            out_reader, out_writer = await asyncio.open_connection(address, 443)
        except OSError as err:
            LOG.warning("no connection to %s: %s", host, err)
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return
        with contextlib.closing(out_writer):
            writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
            await asyncio.gather(copy(reader, out_writer), copy(out_reader, writer))


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    # Only the network of the playground reaches this port.
    server = await asyncio.start_server(serve, "0.0.0.0", PORT)  # noqa: S104
    await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
