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


def _script(args: tuple[str, ...]) -> str | None:
    """The script of ``sh -c``."""
    shell = args[0].split("/")[-1] in {"sh", "bash", "dash", "zsh"}
    # The shell, the flag and the script.
    return args[2] if shell and len(args) > 2 and args[1].endswith("c") else None  # noqa: PLR2004


def _comment(args: tuple[str, ...]) -> str | None:
    # The default agent exports the trace context before each command.
    lines = (_script(args) or "").lstrip().split("\n")
    first = next((s for s in lines if not s.startswith("export TRACEPARENT=")), "")
    return clean(first[1:].strip(), 100) or None if first.startswith("#") else None


def title_of_tree(tree: list[Process]) -> str:
    """A tool can start a command below a long script of its own. So the first comment
    counts. With no comment, a script with many lines gives its place to the first
    process below it that runs something else."""
    for p in tree:
        if title := _comment(p.args):
            return title
    root = tree[0]
    if "\n" in (_script(root.args) or "").strip():
        return next((p.title for p in tree if p.args != root.args), root.title)
    return root.title


def title_of(args: tuple[str, ...], command: str) -> str:
    program = args[0].split("/")[-1]
    if title := _comment(args):
        return title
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


def system_unit(unit: str, baseline: set[str]) -> bool:
    """Only a known image unit belongs in the system fold."""
    return (
        not unit
        or unit in baseline
        or ("@" in unit and unit.partition("@")[0] + "@.service" in baseline)
    )


def trees(
    processes: list[Process], manifest: Manifest | None
) -> tuple[list[Process], list[list[Process]], bool]:
    """Choose the oldest leader. Other leaders can be detached commands.
    Never offer Stop for a leader, an orphan, or an unidentified worker."""
    if not manifest or not manifest.agent_service:
        return [], [], False
    members = [p for p in processes if p.unit == manifest.agent_service and p.pid > 1]
    leader = min(
        (p for p in members if p.parent == 1),
        key=lambda p: (p.started, p.pid),
        default=None,
    )
    program = [leader] if leader else []
    worker = manifest.agent_worker
    if leader and worker:
        program.extend(
            p
            for p in members
            if p.parent == leader.pid and p.args[1 : 1 + len(worker)] == worker
        )
    identified = bool(leader and (not worker or len(program) > 1))
    protected = {p.pid for p in program}
    pending = {p.pid: p for p in members if p.pid not in protected}
    children: dict[int, list[Process]] = {}
    roots = []
    for p in pending.values():
        if p.parent in pending:
            children.setdefault(p.parent, []).append(p)
        else:
            roots.append(p)
    commands = []
    # A missing parent or a false cycle must not hide the other commands.
    for root in [*roots, *pending.values()]:
        if pending.pop(root.pid, None) is None:
            continue
        tree = [root]
        for node in tree:
            tree.extend(
                p for p in children.get(node.pid, ()) if pending.pop(p.pid, None)
            )
        commands.append(tree)
    return program, commands, identified


def groups(
    now: Inside, manifest: Manifest | None, rows: list[dict[str, Any]], shown: int
) -> dict[str, Any]:
    by_pid = {row["pid"]: row for row in rows}
    program, commands, identified = trees(now.processes, manifest)
    baseline = manifest.image_services if manifest else None
    known = baseline is not None
    image = set(baseline or ())
    used: set[int] = set()

    def entry(title: str, members: list[Process]) -> dict[str, Any]:
        root = members[0]
        used.update(p.pid for p in members)
        items = [by_pid[p.pid] for p in members]
        rates = [r["cpu"] for r in items if r["cpu"] is not None]
        return {
            "title": title,
            "pid": root.pid,
            "started": root.started,
            "age": None
            if now.uptime is None
            else max(0, (now.uptime - root.started) // 100),
            "cpu": round(sum(rates), 4) if rates else None,
            "memory": min(sum(p.memory for p in members), 2**53 - 1),
            "ports": sorted(
                {port for p in members for port in now.ports.get(p.pid, ())}
            ),
            "items": items,
        }

    agent = entry("Agent program", program) if program else None
    parents = {p.pid for p in program}
    work = [
        {
            **entry(title_of_tree(tree), tree),
            "stoppable": identified and tree[0].parent in parents,
        }
        for tree in commands
    ]
    units: dict[str, list[Process]] = {}
    for p in now.processes:
        if p.pid not in used and not system_unit(p.unit, image):
            units.setdefault(p.unit, []).append(p)
    services = [
        {**entry(name, units[name]), "description": now.descriptions.get(name)}
        for name in sorted(units)
    ]
    system = [r for r in rows if r["pid"] not in used]
    return {
        "program": agent,
        "commands": work,
        "services": services,
        "services_known": known,
        "agent_known": bool(manifest and manifest.agent_service),
        "program_known": identified,
        "system": system[:shown],
        "omitted": len(system[shown:]),
    }
