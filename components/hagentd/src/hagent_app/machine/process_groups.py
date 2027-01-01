"""Group a bounded snapshot of the machine. Never infer ownership from a title."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hagent_app.machine.manifest import Manifest
    from hagent_app.machine.monitor import Inside


@dataclass(frozen=True, slots=True)
class Process:
    pid: int
    started: int
    ticks: int
    memory: int
    command: str
    parent: int
    unit: str
    args: tuple[str, ...]
    title: str


def clean(text: str, limit: int) -> str:
    safe = "".join(c if c.isprintable() else " " for c in text)
    return safe if len(safe) <= limit else safe[:limit] + "…"


def title_of(args: tuple[str, ...], command: str) -> str:
    program = args[0].split("/")[-1]
    if (
        program in {"sh", "bash", "dash", "zsh"}
        and len(args) >= 3  # noqa: PLR2004 - shell, flag, script
        and args[1].endswith("c")
    ):
        first = args[2].lstrip().partition("\n")[0]
        if first.startswith("#") and first[1:].strip():
            return clean(first[1:].strip(), 100)
    if "--session" in args and any(
        a.split("/")[-1] in {"agent-cli", "agent_cli"} for a in args
    ):
        at = args.index("--session") + 1
        if at < len(args):
            return clean(f"Sub-agent · {args[at]}", 100)
    if program.startswith("tmux"):
        if "-s" in args and args.index("-s") + 1 < len(args):
            return clean(f"tmux · {args[args.index('-s') + 1]}", 100)
        return "tmux server" if "server" in program else clean(command, 100)
    return clean(command, 100)


def trees(
    processes: list[Process], manifest: Manifest | None
) -> tuple[list[Process], list[list[Process]]]:
    """Only descendants of a unique service leader can be stopped. The optional
    worker is the main program below a supervisor. Adopted children are siblings."""
    if not manifest or not manifest.agent_service:
        return [], []
    members = [p for p in processes if p.unit == manifest.agent_service and p.pid > 1]
    leaders = [p for p in members if p.parent == 1]
    if len(leaders) != 1:
        return members, []
    program = leaders.copy()
    worker = manifest.agent_worker
    if worker:
        program.extend(
            p
            for p in members
            if p.parent == leaders[0].pid and p.args[1 : 1 + len(worker)] == worker
        )
    children: dict[int, list[Process]] = {}
    for p in members:
        if p not in program:
            children.setdefault(p.parent, []).append(p)
    commands = []
    for parent in program.copy():
        for root in children.pop(parent.pid, []):
            tree = [root]
            for node in tree:
                tree.extend(children.pop(node.pid, []))
            commands.append(tree)
    # A parent can exit during the read. Keep its children visible, without Stop.
    for rest in children.values():
        program.extend(rest)
    return program, commands


def groups(
    now: Inside, manifest: Manifest | None, rows: list[dict[str, Any]], shown: int
) -> dict[str, Any]:
    by_pid = {row["pid"]: row for row in rows}
    program, commands = trees(now.processes, manifest)
    baseline = manifest.image_services if manifest else None
    known = baseline is not None and now.local is not None
    local = set(now.local or {}).difference(baseline or ())
    used: set[int] = set()

    def entry(title: str, members: list[Process]) -> dict[str, Any]:
        root = members[0]
        used.update(p.pid for p in members)
        items = [by_pid[p.pid] for p in members]
        rates = [r["cpu"] for r in items]
        return {
            "title": title,
            "pid": root.pid,
            "started": root.started,
            "age": None
            if now.uptime is None
            else max(0, now.uptime - root.started // 100),
            "cpu": None if None in rates else round(sum(rates), 4),
            "memory": min(sum(p.memory for p in members), 2**53 - 1),
            "ports": sorted(
                {port for p in members for port in now.ports.get(p.pid, ())}
            ),
            "items": items,
        }

    agent = entry("Agent program", program) if program else None
    work = [entry(tree[0].title, tree) for tree in commands]
    units: dict[str, list[Process]] = {}
    for p in now.processes:
        if p.pid not in used and p.unit and (p.unit in local or not known):
            units.setdefault(p.unit, []).append(p)
    services = [
        {**entry(name, units[name]), "description": (now.local or {}).get(name)}
        for name in sorted(units)
    ]
    system = [r for r in rows if r["pid"] not in used]
    return {
        "program": agent,
        "commands": work,
        "services": services,
        "services_known": known,
        "agent_known": bool(manifest and manifest.agent_service),
        "system": system[:shown],
        "omitted": len(system[shown:]),
    }
