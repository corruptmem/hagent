"""The gate to the real Incus: it gives the app one project, not the whole computer.

The socket of Incus is root on this computer. Incus also takes a certificate on this
socket, and a certificate can be restricted to one project. ``play.py`` makes such a
certificate for each start. Only this program has it, and it sees the real socket.

The app gets another socket. This program sends each connection there on to Incus, in
TLS with the certificate. It reads nothing of what it forwards. So the app works as on
a real installation, and Incus refuses each other project.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import ssl
from pathlib import Path

INCUS = "/var/lib/incus/unix.socket"
SOCKET = Path("/run/incus/unix.socket")
CERTIFICATE = Path("/run/certificate.pem")
# Incus starts TLS on its local socket after this line.
START = b"STARTTLS\n"


def context() -> ssl.SSLContext:
    """TLS with the certificate of this playground. The socket is a file of root, so
    the certificate of the server proves nothing more."""
    CERTIFICATE.touch(mode=0o600)
    CERTIFICATE.write_text(os.environ["PLAYGROUND_INCUS_CERTIFICATE"])
    found = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    found.check_hostname = False
    found.verify_mode = ssl.CERT_NONE
    found.load_cert_chain(CERTIFICATE)
    CERTIFICATE.unlink()
    return found


async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()


async def main() -> None:
    tls = context()

    async def connected(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        with contextlib.closing(writer), contextlib.suppress(OSError):
            inner_reader, inner_writer = await asyncio.open_unix_connection(INCUS)
            with contextlib.closing(inner_writer):
                inner_writer.write(START)
                await inner_writer.start_tls(tls, server_hostname="incus")
                # TLS cannot close one direction only, so the first end is the end.
                ways = {
                    asyncio.create_task(copy(reader, inner_writer)),
                    asyncio.create_task(copy(inner_reader, writer)),
                }
                await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
                for way in ways:
                    way.cancel()

    SOCKET.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(connected, SOCKET)
    await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
