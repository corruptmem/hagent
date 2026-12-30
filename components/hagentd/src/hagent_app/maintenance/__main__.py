"""The maintenance mode from the host (TASK-288, deploy/standalone/README.md).

Run it in the app container as root, for example
``sudo podman exec hagent python -m hagent_app.maintenance status``.

- ``start [--prepare SECONDS] [--expected SECONDS] [--reason TEXT]``: plan a
  shutdown and tell the agents.
- ``cancel``: end a planned shutdown before it takes effect.
- ``status``: print the state.
- ``wait [--timeout SECONDS]``: wait until no agent runs. A restart of the app does
  not end the wait, so the command also works after an update.
- ``end``: end the maintenance mode and start the agents.

Each command prints the state as JSON on the standard output, and an error on the
standard error. The exit status:

- 0: done. For ``wait``: the maintenance mode is on.
- 1: the app refused the command.
- 2: a wrong argument.
- 3: ``wait`` found no open shutdown, for example after a cancel.
- 4: the time of ``wait`` is over.
- 5: the app does not run, or it starts now.
- 6: the answer of the app is too large.

While the app cannot check that no agent runs, the state stays ``stopping``, and
``fault`` says why. ``wait`` prints this text on the standard error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

from hagent_app.backup.control import AnswerTooLargeError, send, socket_path

COMMAND = "maintenance"
DONE, REFUSED, USAGE, NO_SHUTDOWN, TIMEOUT, NO_APP, TOO_LARGE = range(7)
CALL_SECONDS = 30.0
POLL_SECONDS = 1.0


async def call(path: Path, body: dict[str, Any]) -> dict[str, Any] | None:
    """One command. ``None``: the app does not answer now."""
    try:
        answer = await send(path, f"{COMMAND} {json.dumps(body)}", CALL_SECONDS)
    except OSError, TimeoutError, ValueError:
        return None
    # The app gives a state or a code. Without one, it stops while it answers.
    if answer is None or not answer.keys() & {"status", "state", "code"}:
        return None
    return None if answer.get("code") == "starting" else answer


def _show(answer: dict[str, Any]) -> None:
    print(json.dumps(answer["status"], indent=2))


async def once(path: Path, body: dict[str, Any]) -> int:
    try:
        answer = await call(path, body)
    except AnswerTooLargeError as err:
        print(f"the app runs, but {err}", file=sys.stderr)
        return TOO_LARGE
    if answer is None:
        print("the app does not run, or it starts now", file=sys.stderr)
        return NO_APP
    if not answer["ok"]:
        print(f"{answer['code']}: {answer['error']}", file=sys.stderr)
        return REFUSED
    _show(answer)
    return DONE


async def _details(path: Path, state: str) -> dict[str, Any] | None:
    """The whole state for the end of a wait. It can differ from ``state``, which is
    some moments older. ``None``: the app does not answer now."""
    try:
        answer = await call(path, {"do": "status"})
    except AnswerTooLargeError as err:
        print(f"only the state, because {err}", file=sys.stderr)
        return {"state": state}
    if answer is None or not answer["ok"]:
        return None
    return dict(answer["status"])


async def wait(path: Path, timeout: float | None) -> int:  # noqa: ASYNC109 - the time of the caller
    end = None if timeout is None else time.monotonic() + timeout
    fault = None
    while True:
        answer = await call(path, {"do": "state"})
        if answer is not None and answer["ok"]:
            state = answer["state"]
            if answer["fault"] != fault:
                fault = answer["fault"]
                print(fault or "the fault is over", file=sys.stderr)
            if state in {"maintenance", "off"}:
                status = await _details(path, state)
                # The output and the exit status come from one answer.
                if status is not None and status["state"] in {"maintenance", "off"}:
                    print(json.dumps(status, indent=2))
                    on = status["state"] == "maintenance"
                    return DONE if on else NO_SHUTDOWN
        if end is not None and time.monotonic() >= end:
            print("the time is over: the maintenance mode is not on", file=sys.stderr)
            return TIMEOUT
        await asyncio.sleep(POLL_SECONDS)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m hagent_app.maintenance")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="plan a shutdown and tell the agents")
    start.add_argument("--prepare", type=int, help="seconds to prepare (300)")
    start.add_argument("--expected", type=int, help="expected length in seconds (300)")
    start.add_argument("--reason", help="a text for the agents")
    sub.add_parser("cancel", help="end a planned shutdown before it takes effect")
    sub.add_parser("status", help="print the state as JSON")
    waits = sub.add_parser("wait", help="wait until no agent runs")
    waits.add_argument("--timeout", type=float, help="the most seconds (no limit)")
    sub.add_parser("end", help="end the maintenance mode and start the agents")
    args = parser.parse_args(argv)
    path = socket_path()
    if args.command == "wait":
        return asyncio.run(wait(path, args.timeout))
    body: dict[str, Any] = {"do": args.command}
    if args.command == "start":
        given = {
            "prepare_seconds": args.prepare,
            "expected_seconds": args.expected,
            "reason": args.reason,
        }
        body |= {k: v for k, v in given.items() if v is not None}
    return asyncio.run(once(path, body))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
