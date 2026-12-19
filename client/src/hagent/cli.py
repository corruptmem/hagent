"""The ``hagent`` program (TASK-84).

A command of a code turn (the ``run_command`` tool) runs ``hagent``. Each
subcommand sends one call over the channel of the command
(``hagent._socket``). The app runs it through its tool executor, as a call
from code: the scope check, the audit log and the budget apply. The app
has no approvals (TASK-159).

The safe defaults:

- A write is a dry run unless the subcommand gets ``--live``: the app
  records it and does not make it. ``HAGENT_LIVE=1`` has the same effect.
- ``hagent invoke`` runs the entry function in test mode: each write is a
  dry run, always.

``hagent --help`` lists the subcommands. ``hagent <group> <command> --help``
gives the arguments, the defaults, the live rule and an example. ``--json``
prints the reply of the app as JSON.

The options of each subcommand come from the specs of the tools
(``hagent._commands``), which the app generates from its tool registry.
"""

import argparse
import json
import sys
from dataclasses import dataclass, field
from typing import Any, NoReturn

from hagent import _socket
from hagent._call import ToolError, send
from hagent._commands import TOOLS


@dataclass(frozen=True)
class Command:
    """One subcommand: its words, the tool, an example and fixed arguments."""

    words: tuple[str, ...]
    tool: str
    example: str
    summary: str = ""
    fixed: dict[str, Any] = field(default_factory=dict)
    # Arguments of the tool that the subcommand does not offer.
    hidden: tuple[str, ...] = ()


TARGET = '\'{"entity_id": "light.room_a"}\''
COMMANDS: tuple[Command, ...] = (
    Command(
        ("ha", "state"),
        "ha.get_state",
        "hagent ha state --entity-id sensor.room_a_temperature",
    ),
    Command(
        ("ha", "find"),
        "ha.find_entities",
        "hagent ha find --query kitchen --domain light",
    ),
    Command(
        ("ha", "history"),
        "ha.get_history",
        "hagent ha history --entity-ids sensor.room_a_temperature "
        "--start 2026-11-30T00:00:00+00:00",
    ),
    Command(
        ("ha", "statistics"),
        "ha.get_statistics",
        "hagent ha statistics --statistic-ids sensor.energy "
        "--start 2026-11-01T00:00:00+00:00 --period day",
    ),
    Command(
        ("ha", "call"),
        "ha.call_service",
        f"hagent ha call --domain light --service turn_on --target {TARGET}",
    ),
    Command(
        ("ha", "services"),
        "ha.admin_read",
        "hagent ha services --domain light",
        summary=(
            "List the HA services and their fields (the get_services command "
            "of ha.admin_read; admin level only). --domain keeps one domain."
        ),
        fixed={"command": {"type": "get_services"}},
        hidden=("command",),
    ),
    Command(
        ("ha", "admin-read"),
        "ha.admin_read",
        'hagent ha admin-read --command \'{"type": "config/area_registry/list"}\'',
    ),
    Command(
        ("ha", "admin-change"),
        "ha.admin_change",
        'hagent ha admin-change --command \'{"type": '
        '"config/entity_registry/update", "entity_id": "light.room_a", '
        '"name": "Room A"}\' --live',
    ),
    Command(("knowledge", "list"), "knowledge.list", "hagent knowledge list"),
    Command(
        ("knowledge", "read"),
        "knowledge.read",
        "hagent knowledge read --store-id STORE --path notes.md",
    ),
    Command(
        ("knowledge", "search"),
        "knowledge.search",
        "hagent knowledge search --query 'heating schedule' --limit 5",
    ),
    Command(
        ("knowledge", "write"),
        "knowledge.write",
        "hagent knowledge write --store-id STORE --path notes.md --mode create "
        "--content 'First note.' --live",
    ),
    Command(
        ("knowledge", "delete"),
        "knowledge.delete",
        "hagent knowledge delete --store-id STORE --path notes.md --live",
    ),
    Command(
        ("llm", "ask"),
        "llm.ask",
        'hagent llm ask --model \'{"provider": "openai", "model": '
        "\"gpt-5-mini\"}' --question 'Summarise: ...'",
    ),
    Command(
        ("llm", "decide"),
        "llm.decide",
        "hagent llm decide --values '{\"motion_minutes_ago\": 12}' --questions "
        '\'[{"type": "yes_no", "name": "occupied", "text": "Occupied?"}]\'',
    ),
    Command(
        ("llm", "list-models"),
        "llm.list_models",
        "hagent llm list-models --provider openai --reasoning true",
    ),
    Command(
        ("output", "set"),
        "output.set",
        "hagent output set --values '{\"comfort_index\": 21.5}' --live",
    ),
    Command(("peer", "list"), "peer.list", "hagent peer list"),
    Command(
        ("peer", "send"),
        "peer.send",
        "hagent peer send --to AGENT_ID --text 'The heating is off.' --live",
    ),
    Command(
        ("operator", "ask"),
        "operator.ask",
        "hagent operator ask --question 'Which room first?' --live",
        summary="Removed (TASK-158): each call fails. Use hagent self pin.",
    ),
    Command(
        ("self", "pin"),
        "self.pin",
        "hagent self pin --text 'Which room first: kitchen or hall?' "
        "--title 'Room order' --live",
    ),
    Command(
        ("self", "unpin"),
        "self.unpin",
        "hagent self unpin --pin-id PIN_ID --live",
    ),
    Command(
        ("self", "list-pins"),
        "self.list_pins",
        "hagent self list-pins",
    ),
    Command(
        ("operator", "request-call"),
        "operator.request_call",
        "hagent operator request-call --tool ha.call_service --live",
        summary="Removed (TASK-159): each call fails. Call the tool directly.",
    ),
    Command(
        ("logs", "invocations"),
        "logs.invocations",
        "hagent logs invocations --status failed --limit 5",
    ),
    Command(
        ("logs", "read"),
        "logs.read",
        "hagent logs read --invocation-id INVOCATION_ID",
    ),
    Command(("logs", "errors"), "logs.errors", "hagent logs errors"),
    # TASK-254.3: the reads of the radio store.
    Command(("radio", "scanners"), "radio.list_scanners", "hagent radio scanners"),
    Command(
        ("radio", "devices"),
        "radio.list_devices",
        "hagent radio devices --area kitchen --limit 20",
    ),
    Command(
        ("radio", "device"),
        "radio.get_device",
        "hagent radio device --address AA:BB:CC:DD:EE:FF",
    ),
    Command(
        ("radio", "history"),
        "radio.get_history",
        "hagent radio history --device AA:BB:CC:DD:EE:FF "
        "--since 2026-12-18T10:00:00+00:00 --resolution minute",
    ),
    Command(("radio", "present"), "radio.list_present", "hagent radio present"),
    Command(
        ("invoke",),
        "code.test_invoke",
        'hagent invoke --kind event --data \'{"entity_id": '
        '"sensor.room_a_temperature", "new_state": {"state": "19.5"}}\'',
        summary=(
            "Run the entry function of the working tree once, in test mode, "
            "on a synthetic invocation (--kind, --text, --data, --caller) or "
            "on a recorded invocation (--invocation-id). Each write is a dry "
            "run and LLM calls do not run. Prints the result, the would-be "
            "writes, the calls, the output and the time."
        ),
    ),
)
# The tools whose calls never write outside a test: no --live option.
NO_LIVE = frozenset({"code.test_invoke"})
# The tools that call a model: they run without --live (the app runs them in
# a dry run too) and count toward the daily budget.
MODEL_TOOLS = frozenset({"llm.ask", "llm.decide"})
GROUPS = {
    "ha": "Read and control Home Assistant.",
    "knowledge": "Read and write the knowledge stores.",
    "llm": "Ask a chat model or a decision model, or list the models.",
    "output": "Set the values of an output of the agent.",
    "peer": "List the peer agents and send them a message.",
    "operator": "Removed tools. Use hagent self pin to ask the operator.",
    "self": "Pin a chat message for the operator, and list or unpin your pins.",
    "logs": "Read the invocation records of the agent code.",
    "radio": "Read the radio store: the Bluetooth scanners, devices and history.",
}
LIVE_RULE = (
    "Live rule: this command writes. Without --live (or HAGENT_LIVE=1) it is a "
    "dry run: the app checks and records the write and does not make it. With "
    "--live the write is real, under the normal checks."
)
READ_RULE = "This command only reads. It has no --live option."
MODEL_RULE = (
    "This command calls a model. It runs without --live and counts toward the "
    "daily budget of the agent. It has no --live option."
)
TEST_RULE = (
    "Live rule: the run is always a test: each write of the code is a dry run, "
    "and LLM calls do not run. It has no --live option."
)


def _writes(command: Command) -> bool:
    """True for a command whose write is a dry run unless ``--live``."""
    return (
        bool(TOOLS[command.tool]["writes"])
        and command.tool not in NO_LIVE
        and command.tool not in MODEL_TOOLS
    )


def _flag(name: str) -> str:
    return "--" + name.replace("_", "-")


def _type_text(arg: dict[str, Any]) -> str:
    types = [t for t in arg["types"] if t != "null"]
    text = " or ".join(types) if types else "any"
    if "choices" in arg:
        text = "one of " + ", ".join(str(c) for c in arg["choices"])
    parts = [text]
    if arg["required"]:
        parts.append("required")
    elif "default" in arg:
        parts.append(f"default {json.dumps(arg['default'])}")
    return "; ".join(parts)


def _value(arg: dict[str, Any], raw: str) -> Any:
    """The JSON value of one option. A text is a text; other types take
    JSON, and a text where the type allows it."""
    types = set(arg["types"])
    if types <= {"string", "null"}:
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        if "string" in types or "any" in types:
            return raw
        msg = f"{_flag(arg['name'])}: {raw!r} is not valid JSON"
        raise argparse.ArgumentTypeError(msg) from None


def _parsed(arg: dict[str, Any]) -> Any:
    def parse(raw: str) -> Any:
        return _value(arg, raw)

    parse.__name__ = "JSON" if set(arg["types"]) - {"string", "null"} else "text"
    return parse


def _epilog(command: Command, spec: dict[str, Any]) -> str:
    if command.tool in NO_LIVE:
        rule = TEST_RULE
    elif command.tool in MODEL_TOOLS:
        rule = MODEL_RULE
    elif spec["writes"]:
        rule = LIVE_RULE
    else:
        rule = READ_RULE
    return (
        f"{rule}\n\n"
        "Values: a text option takes the text. Other options take JSON, for "
        'example 5, true, ["a", "b"] or \'{"k": 1}\'. An array option can '
        "repeat: --x a --x b. --args takes the whole argument object as JSON; "
        "the options win over it.\n\n"
        f"Tool: {command.tool}\n\nExample:\n  {command.example}"
    )


def _add_command(sub: Any, command: Command, common: argparse.ArgumentParser) -> None:
    spec = TOOLS[command.tool]
    summary = command.summary or spec["description"]
    parser = sub.add_parser(
        command.words[-1],
        help=summary.split(". ")[0].rstrip(".") + ".",
        description=summary,
        epilog=_epilog(command, spec),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    parser.set_defaults(command=command)
    for arg in spec["args"]:
        if arg["name"] in command.hidden:
            continue
        options: dict[str, Any] = {
            "dest": f"arg_{arg['name']}",
            "default": None,
            "help": "; ".join(x for x in (arg.get("help"), _type_text(arg)) if x),
            "type": _parsed(arg),
            "metavar": "VALUE",
        }
        if "array" in arg["types"]:
            options["action"] = "append"
        parser.add_argument(_flag(arg["name"]), **options)
    if command.words == ("ha", "services"):
        parser.add_argument(
            "--domain", default=None, help="keep only the services of this domain"
        )
    if _writes(command):
        parser.add_argument(
            "--live",
            action="store_true",
            help="make the write real (default: a dry run that the app records)",
        )
    parser.add_argument(
        "--args",
        dest="raw_args",
        default=None,
        metavar="JSON",
        help="the whole argument object as JSON; the options win over it",
    )


def parser() -> argparse.ArgumentParser:
    """The argument parser of the program."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--json", action="store_true", help="print the reply of the app as JSON"
    )
    root = argparse.ArgumentParser(
        prog="hagent",
        description=(
            "Call the tools of this code agent from a command. Each call goes "
            "through the app: scope check, audit log and budget. A write is a "
            "dry run unless you add --live (or set HAGENT_LIVE=1). Use "
            "'hagent <group> <command> --help' "
            "for the arguments and an example."
        ),
        epilog=_overview(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    groups = root.add_subparsers(title="subcommands", metavar="<group>")
    nested: dict[str, Any] = {}
    for command in COMMANDS:
        if len(command.words) == 1:
            _add_command(groups, command, common)
            continue
        group = command.words[0]
        if group not in nested:
            group_parser = groups.add_parser(
                group,
                help=GROUPS[group],
                description=GROUPS[group],
                parents=[common],
            )
            nested[group] = group_parser.add_subparsers(
                title="commands", metavar="<command>"
            )
        _add_command(nested[group], command, common)
    return root


def _overview() -> str:
    lines = ["Subcommands:"]
    width = max(len(" ".join(c.words)) for c in COMMANDS)
    for command in COMMANDS:
        spec = TOOLS[command.tool]
        summary = command.summary or spec["description"]
        first = summary.split(". ")[0].rstrip(".")
        mark = " [writes]" if _writes(command) else ""
        lines.append(f"  {' '.join(command.words):<{width}}  {first}{mark}")
    return "\n".join(lines)


def _arguments(command: Command, values: argparse.Namespace) -> dict[str, Any]:
    args: dict[str, Any] = {}
    if values.raw_args is not None:
        try:
            given = json.loads(values.raw_args)
        except ValueError as err:
            _usage(f"--args is not valid JSON: {err}")
        if not isinstance(given, dict):
            _usage("--args must be a JSON object")
        args.update(given)
    for arg in TOOLS[command.tool]["args"]:
        value = getattr(values, f"arg_{arg['name']}", None)
        if value is None:
            continue
        if isinstance(value, list) and "array" in arg["types"]:
            items: list[Any] = []
            for item in value:
                items.extend(item if isinstance(item, list) else [item])
            value = items
            if len(value) == 1 and "string" in arg["types"]:
                value = value[0]
        args[arg["name"]] = value
    args.update(command.fixed)
    return args


def _usage(message: str) -> NoReturn:
    sys.stderr.write(f"hagent: {message}\n")
    raise SystemExit(2)


def _text(value: Any, indent: int = 0) -> list[str]:
    pad = "  " * indent
    if isinstance(value, dict):
        if not value:
            return [pad + "{}"]
        lines: list[str] = []
        for key, item in value.items():
            if isinstance(item, dict | list) and item:
                lines.append(f"{pad}{key}:")
                lines += _text(item, indent + 1)
            else:
                lines.append(f"{pad}{key}: {_scalar(item)}")
        return lines
    if isinstance(value, list):
        if not value:
            return [pad + "[]"]
        lines = []
        for item in value:
            if isinstance(item, dict | list) and item:
                inner = _text(item, indent + 1)
                lines.append(f"{pad}- {inner[0].lstrip()}")
                lines += inner[1:]
            else:
                lines.append(f"{pad}- {_scalar(item)}")
        return lines
    return [pad + _scalar(value)]


def _scalar(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _services(data: Any, domain: str | None) -> Any:
    if domain is None or not isinstance(data, dict):
        return data
    return {domain: data.get(domain, {})}


def _note(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    if data.get("dry_run"):
        return (
            "dry run: the app checked and recorded the write and did not make "
            "it. Add --live to make it real."
        )
    return None


def main(argv: list[str] | None = None) -> int:
    """Run the program. Return the exit code: 0 for success, 1 for an error
    of the call, 2 for a usage error."""
    root = parser()
    values = root.parse_args(argv)
    command: Command | None = getattr(values, "command", None)
    if command is None:
        root.print_help()
        return 2
    args = _arguments(command, values)
    live = bool(getattr(values, "live", False)) or (
        _writes(command) and _socket.live_from_env()
    )
    try:
        data = send(command.tool, args, live=live)
    except ToolError as err:
        if values.json:
            error = {"code": err.code, "message": err.message}
            sys.stdout.write(json.dumps({"ok": False, "error": error}) + "\n")
        else:
            sys.stderr.write(f"hagent: error {err.code}: {err.message}\n")
        return 1
    if command.words == ("ha", "services"):
        data = _services(data, values.domain)
    note = _note(data)
    if values.json:
        sys.stdout.write(json.dumps({"ok": True, "data": data}, ensure_ascii=False))
        sys.stdout.write("\n")
    else:
        sys.stdout.write("\n".join(_text(data)) + "\n")
    if note is not None:
        sys.stderr.write(f"hagent: {note}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
