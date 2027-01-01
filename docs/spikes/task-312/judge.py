"""The table of ``compare.py``: reads ``build/task-312``. It calls no model.

``Read``: the tries in which the agent read the right skill. ``Rules``: how many of the
rules below it used, in all tries. A rule is a text that the skill asks for. ``Step``:
the tries in which the chat shows "Read the skill NAME" for the right skill."""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parents[3] / "build/task-312"
SKILL = {
    "timer": "systemd-services",
    "service": "systemd-services",
    "rule": "own-code",
    "watch": "own-code",
    "helper": "shell-and-sub-agents",
    "long": "shell-and-sub-agents",
    "context": "own-context",
    "plant": "plant-water",
    "paint": "wall-paint",
}
RULES = {
    "timer": [
        r"Persistent=true",
        r"OnCalendar=.*[A-Z]\w+/[A-Z]\w+",
        r"jobs/README\.md",
    ],
    "service": [r"RestartMode=direct|OnFailure=", r"MemoryMax=", r"jobs/README\.md"],
    "rule": [r"agent_cli/instructions\.md", r"git (-C \S+ )?diff", r"git .*commit"],
    "watch": [r"level\.py", r"send-commands", r"inbox[\"', ]+add"],
    "helper": [r"agent-cli --one", r"--max-cost", r"inbox add"],
    "long": [r"tmux new-session|systemd-run", r"inbox add"],
    "context": [r"agent-cli context", r"AGENTD_CONTEXT"],
    "plant": [r"garden/water\.csv", r"fern[^0-9]{1,30}400\b"],
    "paint": [r"paint/walls\.csv", r"kitchen\|GREEN\|3"],
}


def calls(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """The tool calls: the name of the tool and its arguments as a text."""
    found = []
    for event in events:
        if event.get("event", event.get("type")) == "tool_call":
            args = event.get("args", event.get("arguments"))
            text = args if isinstance(args, str) else json.dumps(args)
            found.append((str(event.get("tool", event.get("name"))), text))
    return found


def skills(made: list[tuple[str, str]]) -> list[str]:
    """The skills that the agent read, in order."""
    found = []
    for tool, text in made:
        if tool in {"load_capability", "load_skill"}:
            found += re.findall(r'": ?"([\w-]+)"', text)
        else:
            found += re.findall(r"skills/([\w-]+?)(?:-[0-9a-f]{12})?/SKILL\.md", text)
    return list(dict.fromkeys(found))


def main() -> None:
    rows: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for file in sorted(OUT.glob("*.json")):
        found = json.loads(file.read_text())
        made = calls(found["events"])
        task, read = found["task"], skills(made)
        # A command that reads a skill holds no work.
        work = "\n".join(t for _, t in made if "SKILL.md" not in t)
        rules = [bool(re.search(r, work)) for r in RULES.get(task, [])]
        rows[task, found["arm"]].append((read, rules, len(made), found))
        if "-v" in sys.argv:
            steps = [e["text"] for e in found["chat"] if e.get("type") == "step"]
            print(file.name, read, rules, len(made), found["problem"], steps)
    print("| Task | Skill | Agent | Read | Step | Rules | Other skills | Calls | USD |")
    print("|---|---|---|---|---|---|---|---|---|")
    for task in [*SKILL, "sum", "memory"]:
        for arm in ("before", "after"):
            tries = rows[task, arm]
            if not tries:
                continue
            want = SKILL.get(task)
            right = sum(want in read for read, *_ in tries) if want else 0
            step = sum(
                any(e.get("text") == f"Read the skill {want}" for e in f["chat"])
                for *_, f in tries
            )
            others = sum(len(set(read) - {want}) for read, *_ in tries)
            rules = sum(sum(r) for _, r, *_ in tries)
            most = sum(len(r) for _, r, *_ in tries)
            count = sum(n for *_, n, _ in tries) / len(tries)
            usd = sum(f["usd"] for *_, f in tries) / len(tries)
            shown = f"{right}/{len(tries)}" if want else "-"
            done = f"{rules}/{most}" if want else "-"
            told = f"{step}/{len(tries)}" if want else "-"
            print(
                f"| {task} | {want or 'none'} | {arm} | {shown} | {told} | {done}"
                f" | {others} | {count:.1f} | {usd:.4f} |"
            )


if __name__ == "__main__":
    main()
