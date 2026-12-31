"""The log of a running machine for the operator (TASK-210.24).

The app reads the journal of the machine when a panel asks for it, and stores
nothing. (The **journal** is the log of systemd: the output of each service of
the machine, also of the agent.) So a machine that writes logs without end
uses only its own disk.

The machine is hostile, and the read runs a program of the machine:

- The command is fixed (``allowlist.check_exec``): no shell, no text of the
  operator. Only the level and the place in the journal change, and the
  allowlist checks both.
- Root in the machine can replace the program. So the answer is text that
  nobody checked: the app limits its bytes, lines, time and parallel reads, and
  takes only the fields that it knows.
- A log line can hold a key. No log, no table and no error of the app gets it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aiohttp import ClientError

from hagent_app.machine.allowlist import CURSOR, LOG_UNIT, OOM_COMMAND
from hagent_app.machine.browse import BrowseError
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import MachineError
from hagent_app.redact import forms, scrub

if TYPE_CHECKING:
    from hagent_app.machine.incus import IncusClient
    from hagent_app.machine.lifecycle import Machine

_LOG = logging.getLogger(__name__)
# The time of a read of the memory kills.
OOM_SECONDS = 4.0
# The level of the panel and the lowest priority of the journal for it.
LEVELS = {"info": "info", "warn": "warning", "error": "err"}
JOURNAL = (
    "/usr/bin/journalctl",
    "--no-pager",
    "--quiet",
    "--output=json",
    "--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT",
)
_ERR, _WARNING, _INFO = 3, 4, 6
_BYTE = 255
# The agent of a published image, and the agents of the images and the templates
# before TASK-264.2. Only one of them runs in a machine.
AGENT_UNITS = (
    "agentd.service",
    "hagent-agent.service",
    "hagent-template-agent.service",
)
# The services of the system itself. The panel shows them as one source.
_SYSTEM = ("systemd-", "dbus", "getty@", "console-getty", "container-getty@", "user@")
# 2000-01-01 and 2200-01-01 in microseconds: a time outside has no use.
_FIRST, _LAST = 946_684_800_000_000, 7_258_118_400_000_000


@dataclass(frozen=True, slots=True)
class LogLimits:
    """The limits of one read."""

    lines: int = 500
    out_bytes: int = 1024 * 1024
    chars: int = 4000
    seconds: float = 10.0
    agent_reads: int = 3
    all_reads: int = 8


def command(
    level: str, lines: int, days: int, after: str | None, source: str | None = None
) -> tuple[str, ...]:
    """The command of one read. With no ``after``: the newest lines, the newest
    first, so that the limit of the bytes cuts the old ones. Else the first
    lines after that place, the oldest first. The journal itself looks for the
    lines of one service, so a busy service does not hide a quiet one."""
    place = (
        (f"--lines={lines}", f"--since=-{days}d", "--reverse")
        if after is None
        else (f"--lines=+{lines}", f"--after-cursor={after}")
    )
    units: tuple[str, ...] = ()
    if source == "agent":
        units = AGENT_UNITS
    elif source not in {None, "system"}:
        units = (f"{source}.service",)
    # The journal gives the lines of each named unit.
    match = tuple(f"_SYSTEMD_UNIT={unit}" for unit in units)
    return (*JOURNAL, f"--priority={LEVELS[level]}", *place, *match)


def agent_command(lines: int, days: int) -> tuple[str, ...]:
    """The command for the newest lines of the agent, with those that systemd wrote
    about its service. "+" is the "or" of the journal."""
    about = tuple(f"UNIT={unit}" for unit in AGENT_UNITS)
    return (*command("info", lines, days, None, "agent"), "+", *about)


def source_of(unit: Any) -> str:
    """The source of a line: ``agent``, a service of the agent, or
    ``system``."""
    if unit in AGENT_UNITS:
        return "agent"
    if (
        not isinstance(unit, str)
        or not unit.endswith(".service")
        or unit.startswith(_SYSTEM)
    ):
        return "system"
    name = unit.removesuffix(".service")
    # A service of the machine can have the name of one of the two others.
    if name in {"agent", "system"} or not LOG_UNIT.fullmatch(name):
        return "system"
    return name


def _text(value: Any) -> str | None:
    """The message as text. The journal gives bytes as a list of numbers, and
    ``null`` for a message that is too long."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        if value and all(isinstance(v, str) for v in value):
            return "\n".join(value)
        if all(type(v) is int and 0 <= v <= _BYTE for v in value):
            return bytes(value).decode("utf-8", "replace")
    return None


def _digits(value: Any, length: int) -> int | None:
    """A number of the journal: a text of digits, and no other type."""
    if isinstance(value, str) and re.fullmatch(rf"[0-9]{{1,{length}}}", value):
        return int(value)
    return None


def parse_line(
    line: bytes, chars: int, secret_forms: Iterable[str] = ()
) -> dict[str, Any] | None:
    """One line of the answer, or ``None`` for text that is no journal entry.
    The machine can write each value. So each field has one type and one range,
    and a bad line never hides the others. No text holds a secret of
    ``secret_forms`` (``redact.forms``): the filter runs before the cut, so that no
    part of a secret stays."""
    try:
        data = json.loads(line)
    except ValueError, RecursionError:
        return None
    if not isinstance(data, dict):
        return None
    cursor = data.get("__CURSOR")
    if not isinstance(cursor, str) or not CURSOR.fullmatch(cursor):
        return None
    stamp = _digits(data.get("__REALTIME_TIMESTAMP"), 16)
    if stamp is None or not _FIRST <= stamp <= _LAST:
        return None
    priority = _digits(data.get("PRIORITY"), 1)
    if priority is None:
        priority = _INFO
    found = _text(data.get("MESSAGE"))
    text = None if found is None else scrub(found, secret_forms)
    return {
        "cursor": cursor,
        "time": datetime.fromtimestamp(stamp / 1_000_000, UTC).isoformat(),
        "source": scrub(source_of(data.get("_SYSTEMD_UNIT")), secret_forms),
        "level": "error"
        if priority <= _ERR
        else "warn"
        if priority == _WARNING
        else "info",
        # A lone half of a character cannot go into the answer.
        "text": (text or "")[:chars].encode("utf-8", "replace").decode(),
        "cut": text is None or len(text) > chars,
    }


class MachineLogs:
    """The log reads. ``running`` gives the machine of an agent, or raises the
    ``BrowseError`` of a machine that does not run. ``days`` is the age of the
    oldest line: the retention of the traces. ``secrets`` gives the values that no
    line shows."""

    def __init__(
        self,
        incus: IncusClient,
        running: Callable[[str], Awaitable[Machine]],
        days: Callable[[], int],
        limits: LogLimits | None = None,
        *,
        secrets: Callable[[], Iterable[str]] = tuple,
    ) -> None:
        self.secrets = secrets
        self._incus = incus
        self._running = running
        self._days = days
        self._limits = limits or LogLimits()
        self._reads: Counter[str] = Counter()

    def places(self) -> int:
        """The number of the reads that run now."""
        return self._reads.total()

    @contextlib.contextmanager
    def _slot(self, agent_id: str) -> Iterator[None]:
        if (
            self._reads[agent_id] >= self._limits.agent_reads
            or self._reads.total() >= self._limits.all_reads
        ):
            raise BrowseError("busy", "too many log reads run now; try again")
        self._reads[agent_id] += 1
        try:
            yield
        finally:
            self._reads[agent_id] -= 1
            if not self._reads[agent_id]:
                del self._reads[agent_id]

    async def read(
        self,
        agent_id: str,
        level: str = "info",
        after: str | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        """The lines of the minimum ``level`` and of ``source``, the oldest
        first. ``more``: there are more lines than the answer has, before them
        or, with ``after``, after them. ``next`` is the place of the newest
        line that the app read: the next read starts after it."""
        if level not in LEVELS:
            raise BrowseError("bad_request", "level must be info, warn or error")
        if after is not None and not CURSOR.fullmatch(after):
            raise BrowseError("bad_request", "after is not a place in the log")
        if source is not None and not LOG_UNIT.fullmatch(source):
            raise BrowseError("bad_request", "source is not the name of a service")
        limits = self._limits
        args = command(level, limits.lines, self._days(), after, source)
        lines, more = await self._lines(agent_id, args)
        if not lines and more is None:
            if after is not None:
                raise BrowseError("place_lost", "the journal has no such place")
            raise BrowseError("read_failed", "the machine could not read its journal")
        if after is None:
            lines.reverse()
        return {
            "lines": [e for e in lines if source in {None, e["source"]}],
            "next": lines[-1]["cursor"] if lines else after,
            "more": bool(more),
        }

    async def of_agent(self, agent_id: str) -> list[dict[str, Any]]:
        """The newest lines of the agent and of systemd about it, the oldest first."""
        args = agent_command(self._limits.lines, self._days())
        lines, _ = await self._lines(agent_id, args)
        return lines[::-1]

    async def memory_kills(self, agent_id: str) -> list[bytes] | None:
        """The raw lines of systemd about memory kills, the newest first, or ``None``
        when the machine gives none. The machine can write each line. It gets less
        time than the panel: the look at all machines waits for it."""
        try:
            async with asyncio.timeout(OOM_SECONDS):
                machine = await self._running(agent_id)
                found = await self._incus.run_fixed(
                    machine.name, machine.paths, OOM_COMMAND, self._limits.out_bytes
                )
        except (
            BrowseError,
            IncusError,
            MachineError,
            OSError,
            ClientError,
            TimeoutError,
        ) as err:
            _LOG.warning("cannot read the memory kills in %s: %r", agent_id, err)
            return None
        return found.output.split(b"\n")[:-1] if found.cut or not found.code else None

    async def _lines(
        self, agent_id: str, args: tuple[str, ...]
    ) -> tuple[list[dict[str, Any]], bool | None]:
        """The lines in the order of the command, and true when there are more.
        ``None``: the command failed with no line."""
        limits = self._limits
        with self._slot(agent_id):
            try:
                async with asyncio.timeout(limits.seconds):
                    machine = await self._running(agent_id)
                    found = await self._incus.run_fixed(
                        machine.name, machine.paths, args, limits.out_bytes
                    )
            except TimeoutError as err:
                raise BrowseError(
                    "timeout", "the machine did not answer in time"
                ) from err
            except (IncusError, MachineError, OSError, ClientError) as err:
                raise BrowseError(
                    "read_failed", "the app could not read the log of the machine"
                ) from err
        raw = found.output.split(b"\n")
        # The part after the last line end is empty, or the limit cut it.
        secret_forms = forms(self.secrets())
        lines = [
            entry
            for part in raw[:-1][: limits.lines]
            if (entry := parse_line(part, limits.chars, secret_forms)) is not None
        ]
        if not found.cut and found.code != 0 and not lines:
            return [], None
        if found.cut and not lines:
            raise BrowseError("read_failed", "the machine gave no usable log")
        return lines, found.cut or len(raw) - 1 >= limits.lines
