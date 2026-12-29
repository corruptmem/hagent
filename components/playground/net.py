"""The names of the containers, and the proof that Home Assistant (HA) is the one of
the playground. Only the standard library.

A home can have a real HA, and the playground must never talk to it. ``compose.yaml``
gives the containers a network with no way out, and names that no other network has.
``prove_ha`` is the third lock: a program calls it before it sends HA anything but
this one question.
"""

from __future__ import annotations

import hmac
import http.client
import os
import re
import socket
import time

HA_HOST = "ha.playground.invalid"
HA_PORT = 8123
# The container that takes the connections of the person (``door.py``).
DOOR = "door.playground.invalid"
# The container between the app and the model provider (``recorder.py``).
RECORDER = "recorder.playground.invalid"
# HA serves the files of ``/config/www`` with no login.
PROOF_FILE = "playground.txt"
PROOF_PATH = f"/local/{PROOF_FILE}"
WAIT_SECONDS = 120.0


class NotOursError(Exception):
    """This is not the HA of this playground, or it gave no proof."""


def proof() -> str:
    """The random value of this start. ``play.py`` makes it."""
    value = os.environ.get("PLAYGROUND_PROOF", "")
    if not re.fullmatch(r"[0-9a-f]{32}", value):
        msg = "PLAYGROUND_PROOF is not set: start the playground with mise"
        raise NotOursError(msg)
    return value


def prove_ha(
    host: str = HA_HOST, port: int = HA_PORT, seconds: float | None = None
) -> None:
    """Wait until HA shows the random value of this start.

    It sends one kind of request, with no secret and no change: GET of the file. It
    follows no redirect. Another value ends the wait at once.
    """
    wanted = proof()
    if seconds is None:
        seconds = float(os.environ.get("PLAYGROUND_PROOF_SECONDS") or WAIT_SECONDS)
    end = time.monotonic() + seconds
    problem = "no answer"
    while time.monotonic() < end:
        line = http.client.HTTPConnection(host, port, timeout=3)
        try:
            line.request("GET", PROOF_PATH)
            answer = line.getresponse()
            text = answer.read(200).decode("ascii", "replace").strip()
        except (OSError, http.client.HTTPException) as err:
            problem = str(err) or type(err).__name__
        else:
            if answer.status == http.HTTPStatus.OK:
                if hmac.compare_digest(text.encode(), wanted.encode()):
                    return
                msg = (
                    f"{host} is not the Home Assistant of this playground: it shows"
                    " another value. The playground sent it nothing more and stops"
                )
                raise NotOursError(msg)
            # HA answers 404 while it starts.
            problem = f"status {answer.status}"
        finally:
            line.close()
        time.sleep(0.3)
    msg = (
        f"{host} did not prove in {seconds:.0f} s that it is the Home Assistant of"
        f" this playground ({problem}). The playground sent it nothing more and stops"
    )
    raise NotOursError(msg)


def address_of(name: str, seconds: float = 60) -> str:
    """The address of a container of the playground."""
    end = time.monotonic() + seconds
    while True:
        try:
            return socket.gethostbyname(name)
        except OSError:
            if time.monotonic() > end:
                raise
            time.sleep(0.2)
