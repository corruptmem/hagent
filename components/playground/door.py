"""The door of the playground: it takes the connections of the person.

The other containers are in a network with no way out, and Docker publishes no port of
such a network. So this container is in a second network too, and the filter of
``door-net`` lets only answers out there (filter.sh). This program also connects only to
the fixed places of ``targets``. It reads nothing of what it forwards, so no request can
name another place, and no code of an agent runs here.
"""

from __future__ import annotations

import asyncio
import contextlib
import os

APP = "app.playground.invalid"
HA = "ha.playground.invalid"
RECORDER = "recorder.playground.invalid"


def targets(first: int, last: int) -> dict[int, tuple[str, int]]:
    """Each port of this container and the place that it leads to."""
    pages = {port: (APP, port) for port in range(first, last + 1)}
    return {8099: (APP, 8099), 8123: (HA, 8123), 8001: (RECORDER, 8001), **pages}


async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.write_eof()


async def forward(port: int, host: str, to: int) -> asyncio.Server:
    async def connected(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        with contextlib.closing(writer):
            try:
                inner_reader, inner_writer = await asyncio.open_connection(host, to)
            except OSError:
                return
            with contextlib.closing(inner_writer):
                await asyncio.gather(
                    copy(reader, inner_writer), copy(inner_reader, writer)
                )

    # Docker publishes the port on 127.0.0.1 of the computer only.
    return await asyncio.start_server(connected, "0.0.0.0", port)  # noqa: S104


async def main() -> None:
    places = targets(
        int(os.environ["PLAYGROUND_PAGE_PORT_FIRST"]),
        int(os.environ["PLAYGROUND_PAGE_PORT_LAST"]),
    )
    servers = [await forward(port, *place) for port, place in places.items()]
    await asyncio.gather(*(server.serve_forever() for server in servers))


if __name__ == "__main__":
    asyncio.run(main())
