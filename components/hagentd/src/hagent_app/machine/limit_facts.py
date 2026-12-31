"""The facts about the limits of a machine: for the agent (``GET /self/limits``) and
for the card of a request (TASK-301, design-machine section 6).

Each number comes from Incus, from the kernel of the host or from the records of the
app. An unknown number is ``None``."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, get_args

from hagent_app.machine.resources import GIB, MIB, Row, Sample

if TYPE_CHECKING:
    from hagent_app.machine.config import MachineConfig
    from hagent_app.machine.incus import IncusClient

type Field = Literal["memory_mib", "disk_gib", "cpus", "processes"]
FIELDS: tuple[Field, ...] = get_args(Field.__value__)
# The name and the unit of each field, for the agent and for the card.
NAMES: Mapping[Field, tuple[str, str]] = {
    "memory_mib": ("memory", "MiB"),
    "disk_gib": ("disk", "GiB"),
    "cpus": ("cpu", "CPUs"),
    "processes": ("processes", "processes"),
}
# The totals of the host change slowly, and more than one card can ask.
FRESH_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class Host:
    """What the host has, in the units of the fields. ``processes`` has no total."""

    total: Mapping[Field, float | None]
    free: Mapping[Field, float | None]


UNKNOWN_HOST = Host(dict.fromkeys(FIELDS), dict.fromkeys(FIELDS))


def short(value: float | None) -> float | None:
    """A number for a page: at most two digits after the point."""
    if value is None:
        return None
    found = round(value, 2)
    return int(found) if found == int(found) else found


def _number(value: Any) -> float | None:
    ok = isinstance(value, int | float) and not isinstance(value, bool) and value > 0
    return value if ok else None


def host_of(resources: Mapping[str, Any], pool: Mapping[str, Any]) -> Host:
    """The host from ``/1.0/resources`` and the resources of the pool."""
    memory, space = resources.get("memory") or {}, pool.get("space") or {}
    total: dict[Field, float | None] = dict.fromkeys(FIELDS)
    free: dict[Field, float | None] = dict.fromkeys(FIELDS)
    if (size := _number(memory.get("total"))) is not None:
        total["memory_mib"] = size // MIB
        free["memory_mib"] = max(0, size - (memory.get("used") or 0)) // MIB
    if (size := _number(space.get("total"))) is not None:
        total["disk_gib"] = short(size / GIB)
        free["disk_gib"] = short(max(0, size - (space.get("used") or 0)) / GIB)
    total["cpus"] = _number((resources.get("cpu") or {}).get("total"))
    return Host(total, free)


class HostReader:
    """Reads the host. A fault raises: the caller decides what an unknown host
    means."""

    def __init__(
        self,
        incus: IncusClient,
        pool: str,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._incus = incus
        self._pool = pool
        self._clock = clock
        self._last: tuple[float, Host] | None = None

    async def read(self) -> Host:
        if self._last is None or self._clock() - self._last[0] >= FRESH_SECONDS:
            resources, pool = await asyncio.gather(
                self._incus.host_resources(), self._incus.pool_resources(self._pool)
            )
            self._last = (self._clock(), host_of(resources, pool))
        return self._last[1]


def limits_by_field(now: Mapping[str, float | None]) -> dict[Field, float | None]:
    """The limits of ``limits.in_incus`` by the field of a request."""
    percent = now["cpu_percent"]
    return {
        "memory_mib": now["memory_mib"],
        "disk_gib": now["disk_gib"],
        "cpus": None if percent is None else short(percent / 100),
        "processes": now["processes"],
    }


def settings_by_field(config: MachineConfig) -> dict[Field, float]:
    """The machine settings: no request gives more."""
    return {
        "memory_mib": config.memory_mib,
        "disk_gib": config.disk_gib,
        "cpus": short(config.cpu_percent / 100) or 0,
        "processes": config.processes,
    }


def most(
    now: Mapping[Field, float | None], settings: Mapping[Field, float], host: Host
) -> dict[Field, float]:
    """The highest value that a request can give now: the machine setting, but not
    more than the host has. A limit that is above it already stays as it is."""
    found: dict[Field, float] = {}
    for field in FIELDS:
        total = host.total[field]
        value = settings[field] if total is None else min(settings[field], total)
        found[field] = max(value, now[field] or 0)
    return found


def use_by_field(sample: Sample | None) -> dict[Field, float | None]:
    if sample is None:
        return dict.fromkeys(FIELDS)
    use = sample.use
    return {
        "memory_mib": None if use.memory is None else use.memory // MIB,
        "disk_gib": None if use.disk is None else short(use.disk / GIB),
        "cpus": use.cpus,
        "processes": use.processes,
    }


def peak_by_field(row: Row, use: Mapping[Field, float | None]) -> dict[Field, Any]:
    """The peaks since the start of the machine. The store can be a little behind the
    last read. The app keeps no peak of the CPU."""
    stored: dict[Field, float | None] = {
        "memory_mib": None if row.memory_peak is None else row.memory_peak // MIB,
        "disk_gib": None if row.disk_peak is None else short(row.disk_peak / GIB),
        "cpus": None,
        "processes": row.processes_peak,
    }
    return {
        field: None
        if (known := [v for v in (value, use[field]) if v is not None]) == []
        or field == "cpus"
        else max(known)
        for field, value in stored.items()
    }


def sums(machines: Iterable[Mapping[str, float | None]]) -> dict[Field, float | None]:
    """The sum of the limits of all machines. ``None`` when one has no limit: then
    there is no sum to compare with the host."""
    found: dict[Field, float | None] = dict.fromkeys(FIELDS, 0)
    for machine in machines:
        for field, value in limits_by_field(machine).items():
            old = found[field]
            found[field] = None if old is None or value is None else short(old + value)
    return found
