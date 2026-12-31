"""The limits of the machine of one agent (TASK-210.30, design-machine
section 6).

The definition field ``machine.limits`` sets the memory, the CPU time, the
root disk and the processes of one machine. An empty value takes the value of
the machine settings (``MachineConfig``). A value must not be above the setting:
the settings are the ceiling that the operator gives the install, and an agent
definition cannot pass it. Each save of a definition runs ``limit_errors``
(``DefinitionChecker``), so the UI is not the only check.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hagent_app.harness.kinds import MACHINE

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from hagent_app.agents.definition import AgentDefinition, MachineLimits
    from hagent_app.machine.config import MachineConfig

# ``limits.cpu.allowance`` gives the CPU time in a period of 100 ms. One CPU
# is 100 ms in 100 ms.
CPU_PERCENT = 100
# A new limit below the old one leaves the machine at least the rest of this part.
# Else the kernel stops its programs, or each write fails.
SHRINK_SHARE = 0.9


@dataclass(frozen=True, slots=True)
class Limits:
    """The limits that a machine gets."""

    memory_mib: int
    cpu_percent: int
    disk_gib: int
    processes: int

    def mark(self) -> str:
        """The value of the config key ``user.hagent.limits``."""
        return (
            f"{self.memory_mib}MiB {self.cpu_percent}% {self.disk_gib}GiB"
            f" {self.processes}"
        )

    def applied(self, text: Any) -> Limits | None:
        """The wanted limits that Incus got last, from the value ``text`` of the config
        key, or ``None`` for another text. ``self`` are the wanted limits now.

        A decision writes two marks: from before it and from after it. The app saves
        the decision after Incus has it. So the second one counts only when ``self``
        has its values in the fields of the decision."""
        found = [_MARK.fullmatch(part) for part in str(text or "").split("; ")]
        marks = [Limits(*(int(n) for n in m.groups())) for m in found if m is not None]
        if not marks:
            return None
        old, new = marks[0], marks[-1]
        return old if old.changed(new) & new.changed(self) else new

    def changed(self, other: Limits) -> set[str]:
        """The names of the fields with another value in ``other``."""
        return {f for f in FIELDS if getattr(self, f) != getattr(other, f)}


FIELDS = ("memory_mib", "cpu_percent", "disk_gib", "processes")
_MARK = re.compile(r"(\d+)MiB (\d+)% (\d+)GiB (\d+)", re.ASCII)

_SIZE = re.compile(r"(\d+)\s*([kKMGTPE]?i?B?)", re.ASCII)
_UNITS = {
    "": 1, "B": 1,
    "kB": 10**3, "KB": 10**3, "MB": 10**6, "GB": 10**9,
    "TB": 10**12, "PB": 10**15, "EB": 10**18,
    "KiB": 2**10, "MiB": 2**20, "GiB": 2**30,
    "TiB": 2**40, "PiB": 2**50, "EiB": 2**60,
}  # fmt: skip
_ALLOWANCE = re.compile(r"(\d+)ms/(\d+)ms", re.ASCII)
_PERCENT = re.compile(r"(\d+)%", re.ASCII)


def host_memory() -> int:
    """The memory of the host in bytes."""
    return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")


def size_bytes(text: Any) -> int | None:
    """A size of the Incus config in bytes, or ``None``: no limit, or a form
    that the app does not know. Incus takes a memory limit also as a part of the
    memory of the host, for example ``50%``."""
    value = str(text or "")
    if share := _PERCENT.fullmatch(value):
        return host_memory() * int(share[1]) // 100
    match = _SIZE.fullmatch(value)
    unit = None if match is None else _UNITS.get(match[2])
    return None if match is None or unit is None else int(match[1]) * unit


def kept_config(config: Mapping[str, Any]) -> dict[str, str]:
    """The limits of ``config`` in the forms that a revert may write
    (``allowlist.CONFIG_KEYS`` and ``HAND_SET``), without a change of a value. It has
    no disk."""
    found = {
        key: str(config[key])
        for key in ("limits.memory", "limits.cpu.allowance", "limits.processes")
        if config.get(key)
    }
    memory = found.pop("limits.memory", "")
    if _PERCENT.fullmatch(memory):
        found["limits.memory"] = memory
    elif size := size_bytes(memory):
        whole = size % 2**20 == 0
        found["limits.memory"] = f"{size // 2**20}MiB" if whole else f"{size}B"
    return found


def in_incus(data: Mapping[str, Any], image_bytes: int) -> dict[str, float | None]:
    """The limits that the instance ``data`` has now, as ``GET /self`` shows
    them. ``None``: Incus has no such limit. ``image_bytes`` is the part of the
    root disk that the image gets."""
    config = data.get("config") or {}
    memory = size_bytes(config.get("limits.memory"))
    disk = size_bytes(((data.get("devices") or {}).get("root") or {}).get("size"))
    allowance = str(config.get("limits.cpu.allowance") or "")
    cpu: int | None = None
    if match := _ALLOWANCE.fullmatch(allowance):
        cpu = round(int(match[1]) * 100 / max(int(match[2]), 1))
    elif match := _PERCENT.fullmatch(allowance):
        cpu = int(match[1])
    processes = str(config.get("limits.processes") or "")
    return {
        "memory_mib": None if memory is None else memory // 2**20,
        "cpu_percent": cpu,
        "processes": int(processes) if processes.isdecimal() else None,
        "disk_gib": None if disk is None else _gib(disk - image_bytes),
    }


def _gib(size: int) -> float:
    value = round(max(size, 0) / 2**30, 2)
    return int(value) if value == int(value) else value


def effective(config: MachineConfig, limits: MachineLimits | None) -> Limits:
    """The limits of a machine: the value of the definition, else the
    setting. A value above the setting gets the setting: the operator can
    lower a setting after the save of a definition."""
    memory = config.memory_mib
    cpu = config.cpu_percent
    disk = config.disk_gib
    processes = config.processes
    if limits is not None:
        if limits.memory_mib is not None:
            memory = min(limits.memory_mib, memory)
        if limits.cpus is not None:
            cpu = min(max(round(limits.cpus * CPU_PERCENT), 1), cpu)
        if limits.disk_gib is not None:
            disk = min(limits.disk_gib, disk)
        if limits.processes is not None:
            processes = min(limits.processes, processes)
    return Limits(memory, cpu, disk, processes)


def _limit_issue(
    loc: list[str],
    message: str,
    value: float | int,
    limit: float | int,
) -> dict[str, Any]:
    return {
        "loc": loc,
        "msg": message,
        "type": "limit_above_setting",
        "ctx": {"value": value, "limit": limit, "kind": MACHINE.kind},
    }


def _error(
    field: str, message: str, value: float | int, limit: float | int
) -> dict[str, Any]:
    return _limit_issue(["machine", "limits", field], message, value, limit)


def limit_errors(
    definition: AgentDefinition, config: MachineConfig
) -> list[dict[str, Any]]:
    """The errors of the limits of a machine agent against the settings."""
    if definition.kind != MACHINE.kind:
        return []
    limits = definition.machine.limits
    errors: list[dict[str, Any]] = []
    if limits.memory_mib is not None and limits.memory_mib > config.memory_mib:
        errors.append(
            _error(
                "memory_mib",
                f"the memory is at most {config.memory_mib} MiB (machine settings)",
                limits.memory_mib,
                config.memory_mib,
            )
        )
    if limits.cpus is not None and limits.cpus * CPU_PERCENT > config.cpu_percent:
        errors.append(
            _error(
                "cpus",
                f"the CPU time is at most {config.cpu_percent / CPU_PERCENT:g} CPUs"
                " (machine settings)",
                limits.cpus,
                config.cpu_percent / CPU_PERCENT,
            )
        )
    if limits.disk_gib is not None and limits.disk_gib > config.disk_gib:
        errors.append(
            _error(
                "disk_gib",
                f"the disk is at most {config.disk_gib} GiB (machine settings)",
                limits.disk_gib,
                config.disk_gib,
            )
        )
    if limits.processes is not None and limits.processes > config.processes:
        errors.append(
            _error(
                "processes",
                f"the machine has at most {config.processes} processes"
                " (machine settings)",
                limits.processes,
                config.processes,
            )
        )
    return errors


def budget_errors(
    definition: AgentDefinition, type_budget: float | None
) -> list[dict[str, Any]]:
    """The error of a daily budget above the daily budget of all machine
    agents together. Each save of a machine agent runs it (review N2)."""
    daily = definition.budget.daily_usd
    if type_budget is None or daily is None or daily <= type_budget:
        return []
    return [
        _limit_issue(
            ["budget", "daily_usd"],
            (
                f"the daily budget is at most {type_budget:.2f} USD, the daily"
                " budget of all machine agents together (settings)"
            ),
            daily,
            type_budget,
        )
    ]


def defaults_data(
    config: MachineConfig, agent_budget: float, type_budget: float
) -> dict[str, Any]:
    """The default limits and the ceilings of a new machine agent, for the
    page (``GET api/machine/new``)."""
    return {
        "daily_usd": agent_budget,
        "memory_mib": config.memory_mib,
        "cpus": config.cpu_percent / CPU_PERCENT,
        "disk_gib": config.disk_gib,
        "max": {
            "daily_usd": type_budget,
            "memory_mib": config.memory_mib,
            "cpus": config.cpu_percent / CPU_PERCENT,
            "disk_gib": config.disk_gib,
        },
    }


class LimitCheck:
    """The check of ``machine.limits`` and of the daily budget that each save
    of a definition runs (``DefinitionChecker.kind_checks``).

    It holds only the machine settings and the budget of the type, not the
    machine component: the definition checker is in the tool env of each
    agent, and the tools must not reach the agent service
    (``test_tools_no_writer.py``). The machine component sets ``config`` at
    start, and the app binds ``type_budget``."""

    __slots__ = ("config", "type_budget")

    def __init__(self) -> None:
        self.config: MachineConfig | None = None
        # ``None`` until the app binds the machine settings: then no budget
        # check runs.
        self.type_budget: Callable[[], float] | None = None

    def __call__(self, definition: AgentDefinition) -> list[dict[str, Any]]:
        """While the harness does not run, the app cannot run the machine
        either, and the limits are not checked."""
        errors = [] if self.config is None else limit_errors(definition, self.config)
        if self.type_budget is not None:
            errors += budget_errors(definition, self.type_budget())
        return errors
