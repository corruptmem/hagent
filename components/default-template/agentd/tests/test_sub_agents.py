"""The texts about sub-agents name commands and settings that exist."""

from __future__ import annotations

import json
import re
import shlex
import tomllib

from agent_cli.args import parse
from agent_cli.settings import INSTRUCTIONS

TEXT = INSTRUCTIONS.read_text()
PROGRAMS = INSTRUCTIONS.with_name("programs.md")
SECTION = TEXT.partition("\n## Sub-agents\n")[2].partition("\n## ")[0]


def test_each_agent_cli_command_of_the_instructions_works() -> None:
    commands = re.findall(r"agent-cli (--[^;<>`']+)", SECTION)
    options = [parse(shlex.split(command)) for command in commands]
    one, helper = options
    assert (one.one, one.max_cost, one.max_time) == (True, 0.5, 1800)
    assert helper.default_reply is not None
    assert (helper.inbox, helper.default_reply.inbox) == ("helper", "default")
    again = commands[0].replace("--new search", "--continue search")
    assert parse(shlex.split(again)).one
    assert "`--continue search` in place of `--new search`" in " ".join(SECTION.split())


def test_the_instructions_say_what_a_sub_agent_can_do_and_costs() -> None:
    text = " ".join(SECTION.split())
    for part in (
        "from **your** daily budget",
        "**all your rights**",
        "not these instructions and not your chat",
        "tmux kill-session -t search",
        "1.2 GB",
        "/srv/agent/src/agent_cli/programs.md",
    ):
        assert part in text


def test_the_settings_of_the_other_programs_are_complete_files() -> None:
    text = PROGRAMS.read_text()
    (codex,) = re.findall(r"```toml\n(.*?)```", text, re.DOTALL)
    settings = tomllib.loads(codex)
    assert settings["model_provider"] in settings["model_providers"]
    assert settings["web_search"] == "disabled"
    (pi,) = re.findall(r"```json\n(.*?)```", text, re.DOTALL)
    assert json.loads(pi)["providers"].keys() == {"openai", "anthropic"}
