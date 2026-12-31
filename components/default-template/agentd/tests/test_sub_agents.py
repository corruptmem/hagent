"""The texts about sub-agents name commands and settings that exist."""

from __future__ import annotations

import json
import re
import shlex
import tomllib

from agent_cli.args import parse
from agent_cli.settings import INSTRUCTIONS, SKILLS

SKILL = SKILLS / "shell-and-sub-agents"
TEXT = (SKILL / "SKILL.md").read_text()
PROGRAMS = SKILL / "programs.md"
RULES = INSTRUCTIONS.read_text().partition("\n## Sub-agents\n")[2].partition("\n## ")[0]


def _commands(text: str) -> list[str]:
    return re.findall(r"agent-cli (--[^;<>`']+)", text)


def test_each_agent_cli_command_of_the_skill_works() -> None:
    more = (SKILL / "sub-agents.md").read_text().replace("$part", "a")
    commands = _commands(TEXT) + _commands(more)
    options = [parse(shlex.split(command)) for command in commands]
    one, helper, part = options
    # The rule of the instructions: each sub-agent has both limits.
    assert all(option.max_cost and option.max_time for option in options)
    assert (part.one, part.max_cost, part.max_time) == (True, 0.3, 1200)
    assert (one.one, one.max_cost, one.max_time) == (True, 0.5, 1800)
    assert helper.default_reply is not None
    assert (helper.inbox, helper.default_reply.inbox) == ("helper", "default")
    again = commands[0].replace("--new search", "--continue search")
    assert parse(shlex.split(again)).one
    assert "`--continue search` in place of `--new search`" in " ".join(TEXT.split())


def test_the_skill_says_what_a_sub_agent_can_do_and_costs() -> None:
    text = " ".join(TEXT.split())
    for part in (
        "from **your** daily budget",
        "**all your rights**",
        "not your instructions and not your chat",
        "tmux kill-session -t search",
        "1.2 GB",
        "/srv/agent/skills/shell-and-sub-agents/programs.md",
    ):
        assert part in text


def test_the_instructions_have_the_rules_also_without_the_skill() -> None:
    text = " ".join(RULES.split())
    for part in (
        "from **your** daily budget",
        "Set `--max-cost` and `--max-time`",
        "**all your rights**",
        "no text of a stranger as its job",
        "not these instructions and not your chat",
        "must not change the same files",
        "200 MB",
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
