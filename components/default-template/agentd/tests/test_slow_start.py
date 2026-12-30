"""The computer stalls while a command of the shell tool starts."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from fake_channel import FakeChannel
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.workspaces import LocalWorkspaceBackend, _host
from test_agent import Reply, _do, _posts, _returned, settings

from agent_cli.settings import Settings
from agent_cli.tools import STALLED
from agent_cli.turns import cause_of

__all__ = ("settings",)

GRACE = 0.4


@pytest.fixture
def stall(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], list[str]]:
    """Stall the start of one command, ``before`` its process exists, or ``after`` that.
    The whole program gets no time, as in a computer with a busy disk."""
    real, pause = LocalWorkspaceBackend._spawn, time.sleep
    monkeypatch.setattr(_host, "_SPAWN_GRACE", GRACE)

    def plan(where: str) -> list[str]:
        stalled: list[str] = []

        async def spawn(
            self: Any, command: Any, folder: Path, env: Mapping[str, str]
        ) -> Any:
            text = command if isinstance(command, str) else " ".join(command)
            if "launch.ready" not in text or stalled:
                return await real(self, command, folder, env)
            stalled.append(text)
            if where == "before":
                pause(GRACE + 0.2)
                return await real(self, command, folder, env)
            process = await real(self, command, folder, env)
            pause(GRACE + 0.6)
            # The limit is over before the start is complete.
            await anyio.sleep(1)
            return process

        monkeypatch.setattr(LocalWorkspaceBackend, "_spawn", spawn)
        return stalled

    return plan


def _lives(pid: str) -> bool:
    return Path(f"/proc/{pid}").exists()


async def _run(settings: Settings, command: str) -> tuple[list[str], str]:
    """The results that the model got, and the answer of the turn."""
    seen: list[str] = []

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if (found := _returned(messages)) is not None:
            seen.append(found)
            return "Done."
        return {"shell": {"command": command}}

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "Go."}))
    bodies = [c.body or {} for c in _posts(fake)]
    (answer,) = [b["text"] for b in bodies if "text" in b and b.get("kind") != "step"]
    return seen, str(answer)


@pytest.mark.parametrize("where", ["before", "after"])
async def test_a_stall_at_a_command_does_not_end_the_turn(
    settings: Settings, tmp_path: Path, stall: Callable[[str], list[str]], where: str
) -> None:
    stalled = stall(where)
    command = "echo $$ >> pids; exec sleep 7543"
    seen, answer = await _run(settings, command)
    assert len(stalled) == 1
    assert seen == [STALLED]
    assert answer == "Done."
    # Nothing starts it again, and nothing of it stays.
    pids = tmp_path / "pids"
    found = pids.read_text().split() if pids.exists() else []
    assert len(found) == (where == "after")
    assert not any(map(_lives, found))


def test_only_the_limit_of_the_turn_is_a_turn_that_took_too_long() -> None:
    assert "the turn" not in cause_of(TimeoutError("the disk is slow"))
    assert "the disk is slow" in cause_of(TimeoutError("the disk is slow"))
