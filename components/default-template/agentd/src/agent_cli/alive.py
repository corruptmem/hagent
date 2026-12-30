"""The signal to the parent process that this program still responds.

It follows ``sd_notify`` of systemd: the parent gives a socket and a time in the
environment. The signal comes from the event loop. So it says "I respond", and it also
comes during a long model call or a long command. It does not say "I make progress".
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
from collections.abc import MutableMapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Alive:
    """``seconds``: the parent waits this long for the next signal."""

    address: str
    seconds: float

    async def run(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as out:
            out.setblocking(False)
            while True:
                # A parent that is away or slow must not stop the agent.
                with contextlib.suppress(OSError):
                    out.sendto(b"WATCHDOG=1", self.address)
                await asyncio.sleep(self.seconds / 4)


def take(env: MutableMapping[str, str]) -> Alive | None:
    """Take the request of the parent out of ``env``. No program that this one starts
    gets it: else its signal could hide that this program hangs."""
    address = env.pop("NOTIFY_SOCKET", "")
    micros = env.pop("WATCHDOG_USEC", "")
    pid = env.pop("WATCHDOG_PID", "")
    if not address or not micros.isdigit() or int(micros) == 0:
        return None
    if pid and pid != str(os.getpid()):
        return None
    if address.startswith("@"):
        address = "\0" + address[1:]
    return Alive(address, int(micros) / 1_000_000)
