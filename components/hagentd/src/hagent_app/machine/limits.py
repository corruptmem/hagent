"""The limits of the machine of one agent (TASK-210.30, design-machine
section 6).

The definition field ``machine.limits`` sets the memory, the CPU time and
the root disk of one machine. An empty value takes the value of the machine
settings (``MachineConfig``). A value must not be above the setting: the
settings are the ceiling that the operator gives the install, and an agent
definition cannot pass it. Each save of a definition runs ``limit_errors``
(``DefinitionChecker``), so the UI is not the only check.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hagent_app.harness.kinds import MACHINE

if TYPE_CHECKING:
    from collections.abc import Callable

    from hagent_app.agents.definition import AgentDefinition, MachineLimits
    from hagent_app.machine.config import MachineConfig

# ``limits.cpu.allowance`` gives the CPU time in a period of 100 ms. One CPU
# is 100 ms in 100 ms.
CPU_PERCENT = 100


@dataclass(frozen=True, slots=True)
class Limits:
    """The limits that a machine gets."""

    memory_mib: int
    cpu_percent: int
    disk_gib: int


def effective(config: MachineConfig, limits: MachineLimits | None) -> Limits:
    """The limits of a machine: the value of the definition, else the
    setting. A value above the setting gets the setting: the operator can
    lower a setting after the save of a definition."""
    memory = config.memory_mib
    cpu = config.cpu_percent
    disk = config.disk_gib
    if limits is not None:
        if limits.memory_mib is not None:
            memory = min(limits.memory_mib, memory)
        if limits.cpus is not None:
            cpu = min(max(round(limits.cpus * CPU_PERCENT), 1), cpu)
        if limits.disk_gib is not None:
            disk = min(limits.disk_gib, disk)
    return Limits(memory, cpu, disk)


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
