"""Shadow mode is invisible to the agent (TASK-146).

Shadow mode is the test harness of the operator: the app records the HA
and output writes of a code agent and does not send them to HA. The agent
must act as in live mode, so no text that the agent or its code can read
names the mode. These tests scan the texts that reach the agent:

- the fixed texts of the code turn (the prompt, the judge focus, the wake
  texts): the module-level text constants of the modules that build them;
- the descriptions and the argument schemas of the tools of code agents and
  of their turns;
- the app skills of code agents;
- the client library ``hagent`` (the generated modules and the program);
- ``agent.toml`` (TASK-147): the core that the app renders holds no mode,
  so the file of a shadow agent equals the file of a live agent;
- the texts of the judge of the guarded paths (TASK-147): its questions,
  prompts and reasons do not name the mode.

The results of a write in each mode are in ``test_code_shadow.py``
(``test_a_shadow_write_gives_the_result_of_a_live_write``), and the read
overlay in ``test_shadow_overlay.py``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

from hagent_app.agents.store import parse_definition
from hagent_app.code import (
    capabilities,
    conversation,
    goal,
    guard,
    guard_apply,
    guard_model,
    guard_service,
    refusal,
    waker,
    wakes,
)
from hagent_app.envs.files import EnvFiles
from hagent_app.repos.render import AGENT_TOML, core_of, layout_files
from hagent_app.tools import conversation_tools, tree_tools
from hagent_app.tools.base import Tool
from hagent_app.tools.executor import ALL_TOOLS, CODE_TOOL_NAMES
from helpers.agents import definition

import hagent

SHADOW = re.compile(r"shadow", re.IGNORECASE)
SKILLS = Path(conversation.__file__).parent / "skills"
CLIENT = Path(hagent.__file__).parent
# The modules whose text constants reach the prompt of a code turn.
PROMPT_MODULES: tuple[ModuleType, ...] = (
    conversation,
    goal,
    capabilities,
    refusal,
    waker,
    wakes,
)


# The modules of the judge of the guarded paths (TASK-109). Their texts
# reach the judge, and the judge reasons reach the agent.
GUARD_MODULES: tuple[ModuleType, ...] = (
    guard,
    guard_apply,
    guard_model,
    guard_service,
)
# A name of the run mode: the word shadow, the core key ``core.mode``, or
# the mode key of the core.
MODE_NAME = re.compile(r"shadow|core\.mode|\bmode key\b|\blive mode\b", re.I)


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (tuple, list, frozenset, set)):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _texts(key)
            yield from _texts(item)


def _constants(
    modules: tuple[ModuleType, ...] = PROMPT_MODULES,
) -> Iterator[tuple[str, str]]:
    for module in modules:
        for name, value in vars(module).items():
            if name.startswith("__") or isinstance(value, ModuleType):
                continue
            for text in _texts(value):
                yield f"{module.__name__}.{name}", text


def _agent_tools() -> list[Tool]:
    """The tools of code agents (the client library) and of their turns."""
    found: dict[str, Tool] = {t.name: t for t in ALL_TOOLS if t.name in CODE_TOOL_NAMES}
    for module in (conversation_tools, tree_tools):
        for value in vars(module).values():
            if isinstance(value, Tool):
                found.setdefault(value.name, value)
            elif isinstance(value, tuple):
                for item in value:
                    if isinstance(item, Tool):
                        found.setdefault(item.name, item)
    return list(found.values())


def test_the_prompt_texts_do_not_name_shadow_mode() -> None:
    named = [where for where, text in _constants() if SHADOW.search(text)]
    assert named == []
    assert not SHADOW.search(conversation.preamble(goal=False))
    assert not SHADOW.search(conversation.preamble(goal=True))
    assert not SHADOW.search(goal.judge_focus(None))


def test_the_tool_texts_do_not_name_shadow_mode() -> None:
    tools = _agent_tools()
    assert {t.name for t in tools} >= CODE_TOOL_NAMES
    assert {t.name for t in conversation_tools.TURN_TOOLS} <= {t.name for t in tools}
    named = [
        tool.name
        for tool in tools
        if SHADOW.search(
            " ".join(
                (
                    tool.description,
                    tool.code_description or "",
                    json.dumps(tool.args_model.model_json_schema()),
                )
            )
        )
    ]
    assert named == []


def test_the_skills_do_not_name_shadow_mode() -> None:
    files = sorted(SKILLS.rglob("*.md"))
    assert files
    named = [str(f.relative_to(SKILLS)) for f in files if SHADOW.search(f.read_text())]
    assert named == []


def test_the_client_library_does_not_name_shadow_mode() -> None:
    files = sorted(CLIENT.rglob("*.py"))
    assert files
    named = [f.name for f in files if SHADOW.search(f.read_text())]
    assert named == []


def test_the_invocation_mode_has_no_shadow() -> None:
    """The client type and the app type of the invocation mode know only
    live and test. A shadow agent gets live."""
    from hagent_app.code import contract  # noqa: PLC0415 - local to the test

    from hagent import types as client_types  # noqa: PLC0415 - local to the test

    assert contract.Mode.__value__.__args__ == ("live", "test")
    assert client_types.Mode.__value__.__args__ == ("live", "test")


def test_agent_toml_does_not_hold_the_mode() -> None:
    """TASK-147 AC1: the mode is an operator record of the app database.
    The agent.toml of a new shadow agent equals the file of a live agent,
    and its core has no mode key."""
    env = EnvFiles(b"[project]\n", b"version = 1\n")
    live = parse_definition(
        json.dumps(definition(kind="code", operator_instructions="Rule."))
    )
    shadow = live.model_copy(update={"mode": "shadow"})
    files = layout_files(shadow, env)
    assert files[AGENT_TOML] == layout_files(live, env)[AGENT_TOML]
    assert not SHADOW.search(files[AGENT_TOML].decode())
    core = core_of(files[AGENT_TOML])
    assert core is not None
    assert "mode" not in core


def test_the_guard_texts_do_not_name_the_mode() -> None:
    """TASK-147 AC3: the judge questions, prompts and reasons do not name
    the mode."""
    named = [
        where for where, text in _constants(GUARD_MODULES) if MODE_NAME.search(text)
    ]
    assert named == []
    assert not any(MODE_NAME.search(q) for q in guard.DEFAULT_QUESTIONS)
    assert not any(MODE_NAME.search(q) for q in guard.GuardConfig().questions)
