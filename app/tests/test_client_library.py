"""Tests of the client library ``hagent`` and of its generator.

- The generated modules of ``client/src/hagent`` match the tool registry.
- The library validates the arguments, omits the arguments that the caller
  did not give, and raises ``ToolError`` with the code of the app.
- The ``hagent`` program lists each subcommand with its arguments and an
  example.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from hagent._call import CHANNEL_MODULE
from hagent._commands import TOOLS
from hagent_app.client_library import generate
from hagent_app.tools.executor import CODE_TOOL_NAMES
from pydantic import ValidationError

import hagent
from hagent import ToolError, cli, ha, llm, peer

# ------------------------------------------------------------ the generator


def test_the_generated_modules_match_the_tool_registry() -> None:
    """Run ``python -m hagent_app.client_library.generate`` when this fails."""
    for name, text in generate.render().items():
        path = generate.PACKAGE / name
        assert path.read_text() == text, f"{name} is out of date"


def test_each_code_tool_has_one_function() -> None:
    found = set()
    for group in (
        "ha",
        "knowledge",
        "llm",
        "operator",
        "output",
        "peer",
        "radio",
        "self",
    ):
        module = getattr(hagent, group)
        found |= {f"{group}.{name}" for name in module.__all__}
    assert found == CODE_TOOL_NAMES


def test_the_generated_files_pass_ruff() -> None:
    """The drift test above makes the files equal to the output of the
    generator, so this checks the generator output."""
    import subprocess  # noqa: PLC0415 - only here

    root = Path(generate.__file__).resolve().parents[4]
    files = [str(generate.PACKAGE / name) for name in generate.render()]
    for args in (["check"], ["format", "--check"]):
        done = subprocess.run(  # noqa: S603 - fixed arguments
            [sys.executable, "-m", "ruff", *args, *files],
            capture_output=True,
            text=True,
            check=False,
            cwd=root,
        )
        assert done.returncode == 0, done.stdout + done.stderr


# ------------------------------------------------------------ the library


@pytest.fixture
def channel() -> Iterator[list[tuple[str, dict[str, Any]]]]:
    """A fake ``_hagent_channel`` that records each call."""
    sent: list[tuple[str, dict[str, Any]]] = []
    module = types.ModuleType(CHANNEL_MODULE)

    def call(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        sent.append((tool, args))
        if tool == "peer.send":
            return {"ok": False, "error": {"code": "not_a_peer", "message": "no"}}
        return {"ok": True, "data": {"tool": tool}}

    module.call = call  # type: ignore[attr-defined]
    sys.modules[CHANNEL_MODULE] = module
    yield sent
    del sys.modules[CHANNEL_MODULE]


def test_a_call_sends_only_the_given_arguments(
    channel: list[tuple[str, dict[str, Any]]],
) -> None:
    assert ha.find_entities(domain="light") == {"tool": "ha.find_entities"}
    assert channel == [("ha.find_entities", {"domain": "light"})]


def test_a_wrong_argument_type_fails_before_the_call(
    channel: list[tuple[str, dict[str, Any]]],
) -> None:
    with pytest.raises(ToolError) as err:
        ha.find_entities(limit="ten")  # type: ignore[arg-type]
    assert err.value.code == "invalid_arguments"
    with pytest.raises(TypeError):
        ha.get_state(entity_id="light.a", agent_id="other")  # type: ignore[call-arg]
    assert channel == []


def test_an_app_error_raises_tool_error_with_its_code(
    channel: list[tuple[str, dict[str, Any]]],
) -> None:
    with pytest.raises(ToolError) as err:
        peer.send(to="other", text="hi")
    assert (err.value.code, err.value.message) == ("not_a_peer", "no")


def test_outside_the_worker_a_call_fails_with_no_channel() -> None:
    assert CHANNEL_MODULE not in sys.modules
    with pytest.raises(ToolError) as err:
        llm.ask(model={"provider": "openai", "model": "x"}, question="q")
    assert err.value.code == "no_channel"


def test_the_types_of_the_entry_function() -> None:
    base = {
        "id": "inv-1",
        "agent_id": "a",
        "now": "2026-11-28T00:00:00+00:00",
        "mode": "live",
        "commit": {"sha": None, "dirty": True},
    }
    invocation = hagent.parse_invocation(
        base
        | {
            "kind": "event",
            "data": {
                "subscription": {"id": "rooms", "event_type": "state_changed"},
                "count": 1,
                "changes": [{"entity_id": "sensor.a", "origin": "external"}],
            },
        }
    )
    assert isinstance(invocation, hagent.EventInvocation)
    assert invocation.kind == "event"
    assert invocation.commit.dirty
    assert invocation.subscription is not None
    assert invocation.subscription.id == "rooms"
    assert invocation.changes[0].entity_id == "sensor.a"
    schedule = hagent.parse_invocation(
        base
        | {
            "kind": "schedule",
            "data": {
                "schedule": {
                    "id": "tick",
                    "type": "interval",
                    "due_at": "2026-11-28T00:00:00+00:00",
                    "missed_count": 2,
                    "every_seconds": 300,
                },
                "data": {"purpose": "control"},
            },
        }
    )
    assert isinstance(schedule, hagent.ScheduleInvocation)
    assert schedule.schedule is not None
    assert (schedule.schedule.id, schedule.schedule.missed_count) == ("tick", 2)
    assert schedule.schedule_data == {"purpose": "control"}
    for kind, model in (
        ("call", hagent.CallInvocation),
        ("peer", hagent.PeerInvocation),
        ("operator", hagent.OperatorInvocation),
        ("test", hagent.TestInvocation),
    ):
        assert isinstance(hagent.parse_invocation(base | {"kind": kind}), model)
    with pytest.raises(ValidationError):
        hagent.parse_invocation(base | {"kind": "other"})
    result = hagent.Result(outputs={"flow": 41.5}, log="ok")
    assert result.model_dump(mode="json")["outputs"] == {"flow": 41.5}


def test_write_atomic_replaces_the_file(tmp_path: Path) -> None:
    target = tmp_path / "state.json"
    target.write_text("old")
    hagent.files.write_atomic(target, json.dumps({"a": 1}))
    assert json.loads(target.read_text()) == {"a": 1}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


# ------------------------------------------------------------ the program


def _help(*words: str) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit):
        cli.main([*words, "--help"])
    return out.getvalue()


def test_each_tool_of_the_channel_has_a_subcommand() -> None:
    """Each tool of the program has a spec and a subcommand."""
    exposed = {t.name for t in generate.cli_tools()}
    assert set(TOOLS) == exposed
    assert {c.tool for c in cli.COMMANDS} == exposed


def test_the_help_lists_each_subcommand() -> None:
    text = _help()
    for command in cli.COMMANDS:
        assert " ".join(command.words) in text, command.words
    assert "dry run unless you add --live" in text


@pytest.mark.parametrize("command", cli.COMMANDS, ids=lambda c: " ".join(c.words))
def test_each_subcommand_has_a_help_with_an_example(command: cli.Command) -> None:
    """Each subcommand --help names its arguments with their type and
    default, the live rule, the tool and an example."""
    text = _help(*command.words)
    assert f"Tool: {command.tool}" in text
    assert "Example:\n  hagent " + " ".join(command.words) in text
    for arg in TOOLS[command.tool]["args"]:
        if arg["name"] in command.hidden:
            continue
        assert "--" + arg["name"].replace("_", "-") in text, arg["name"]
        if not arg["required"] and "default" in arg:
            assert "default" in text
    spec = TOOLS[command.tool]
    # The usage line and the option list: the rule text can name --live.
    usage = text.split("\n\n", 1)[0]
    has_live = "[--live]" in usage or "\n  --live" in text
    if command.tool == "code.test_invoke":
        assert "always a test" in text
        assert not has_live
    elif command.tool in cli.MODEL_TOOLS:
        assert "counts toward the daily budget" in text
        assert not has_live
    elif spec["writes"]:
        assert "Live rule" in text and has_live
    else:
        assert "only reads" in text and not has_live


def test_the_cli_parses_values_and_merges_args() -> None:
    """Text options stay text, other options take JSON, array options repeat,
    and the options win over --args."""
    parser = cli.parser()
    values = parser.parse_args(
        [
            "ha",
            "state",
            "--entity-id",
            "sensor.a",
            "--entity-id",
            "sensor.b",
            "--times",
            "true",
            "--args",
            '{"attributes": false, "times": false}',
        ]
    )
    args = cli._arguments(values.command, values)
    assert args == {
        "entity_id": ["sensor.a", "sensor.b"],
        "times": True,
        "attributes": False,
    }
    one = parser.parse_args(["ha", "state", "--entity-id", "sensor.a"])
    assert cli._arguments(one.command, one) == {"entity_id": "sensor.a"}
    services = parser.parse_args(["ha", "services", "--domain", "light"])
    assert cli._arguments(services.command, services) == {
        "command": {"type": "get_services"}
    }


def test_the_cli_outside_a_command_fails_with_no_channel(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("HAGENT_CHANNEL_FD", raising=False)
    assert cli.main(["ha", "state", "--entity-id", "sensor.a"]) == 1
    assert "error no_channel" in capsys.readouterr().err
