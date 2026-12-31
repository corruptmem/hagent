"""The texts about sub-agents name commands and settings that exist."""

from __future__ import annotations

import re
import shlex

from agent_cli.args import parse
from agent_cli.settings import SKILLS

SKILL = SKILLS / "shell-and-sub-agents"
TEXT = (SKILL / "SKILL.md").read_text()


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
