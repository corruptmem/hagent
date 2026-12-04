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
- the client library ``hagent`` (the generated modules and the program).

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

from hagent_app.code import capabilities, conversation, goal, refusal, waker, wakes
from hagent_app.tools import conversation_tools, tree_tools
from hagent_app.tools.base import Tool
from hagent_app.tools.executor import ALL_TOOLS, CODE_TOOL_NAMES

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


def _constants() -> Iterator[tuple[str, str]]:
    for module in PROMPT_MODULES:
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
