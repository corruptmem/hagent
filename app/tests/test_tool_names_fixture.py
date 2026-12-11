"""The front-end fixture of tool names holds each tool of a code turn
(TASK-104).

The chat of a code agent shows each tool call with a friendly name. A
front-end test (``frontend/src/toolNames.test.ts``) checks that each name
of ``tool-names.json`` has an entry in ``frontend/src/toolNames.ts``. This
test keeps the fixture equal to the tools that the conversation of a code
agent can offer, so that a new tool fails the front-end test until the map
names it.

The set comes from the code, not from a list here:

- two full turns with every capability on, with the file and shell tools
  (the rig of ``test_code_files``): one with code mode and the tool
  search, one without them (the tool search defers each tool outside the
  eager set, TASK-124);
- the native tools of the turn (web search and web fetch);
- each tool of the app (``ALL_TOOLS``, which holds ``CODE_TOOL_NAMES``),
  also the tools of a pipeline agent and the ones that the scope of the
  test agent hides. A pipeline agent names a tool with a dot
  (``ha.get_state``). The fixture holds the name of a code turn
  (``ha__get_state``), and the map in the UI reads both.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hagent_app.code.conversation import model_tool_name
from hagent_app.code.fixed import Capabilities
from hagent_app.pipeline.tools import ALL_TOOLS
from hagent_app.tools.executor import CODE_TOOL_NAMES
from helpers.fake_github import one_installed_skill
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo
from test_code_conversation import CONTROL_KITCHEN, _chat, _text, _write_goal
from test_code_files import Rig, rig

__all__ = ["rig"]

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "frontend"
    / "src"
    / "test"
    / "fixtures"
    / "tool-names.json"
)
ALL_ON: dict[str, bool] = dict.fromkeys(Capabilities.model_fields, True)


async def _offered(rig: Rig, flags: dict[str, bool], spill_root: Path) -> set[str]:
    """The function and native tools of the first request of a turn."""
    seen: list[AgentInfo] = []

    def reply(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info)
        return _text("done")

    rig.script.reply = reply
    # A turn with a spill store offers read_tool_result and grep_tool_result
    # (TASK-173), as the app does.
    rig.runner.parts.spill_root = spill_root
    # An installed skill adds three tools (TASK-230).
    rig.runner.parts.shared_skills = one_installed_skill
    agent = await rig.agent(
        tools__ha=CONTROL_KITCHEN, capabilities=flags, library_skills=["charts"]
    )
    # A met goal: the verifier accepts the first answer (TASK-118).
    _write_goal(rig, agent, status="done")
    rig.turns += 1
    outcome = await rig.runner(agent, _chat("hello"), rig.turns)
    assert outcome.ok, outcome.error
    names: set[str] = set()
    for info in seen:
        names |= {t.name for t in info.function_tools}
        names |= {t.kind for t in info.model_request_parameters.native_tools}
    return names


async def test_frontend_tool_names_fixture_matches_the_turn_tools(
    rig: Rig, tmp_path: Path
) -> None:
    names: set[str] = set()
    spills = tmp_path / "tool-output"
    names |= await _offered(rig, ALL_ON, spills)
    names |= await _offered(
        rig, {**ALL_ON, "code_mode": False, "tool_search": False}, spills
    )
    names |= {model_tool_name(n) for n in CODE_TOOL_NAMES}
    names |= {model_tool_name(t.name) for t in ALL_TOOLS}
    expected: list[Any] = sorted(names)
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data == expected, (
        "update frontend/src/test/fixtures/tool-names.json and the friendly "
        f"names in frontend/src/toolNames.ts: {json.dumps(expected, indent=2)}"
    )
