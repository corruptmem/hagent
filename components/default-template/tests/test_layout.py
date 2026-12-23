"""The files and folders of hagent that the agent uses, and its own files."""

from __future__ import annotations

from pathlib import Path

import pytest

import hagent_agent
from hagent_agent import channel
from hagent_agent.settings import INSTRUCTIONS, METADATA, Settings


def test_the_defaults_are_the_paths_below_hagent() -> None:
    assert channel.SOCKET == "/hagent/ipc/hagent.sock"
    assert Path("/hagent/run") == METADATA
    assert Settings().metadata == METADATA
    assert Settings.from_env({"HAGENT_AGENT_METADATA": "/x"}).metadata == Path("/x")


def test_the_env_file_can_name_another_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HAGENT_SOCKET", raising=False)
    assert channel.default_socket() == channel.SOCKET
    monkeypatch.setenv("HAGENT_SOCKET", "/elsewhere.sock")
    assert channel.default_socket() == "/elsewhere.sock"


def test_the_instructions_are_a_file_of_this_repository() -> None:
    """A machine can hold ``/etc/hagent-agent/instructions.md`` of an older
    image. The agent must not read it."""
    package = Path(hagent_agent.__file__).parent
    assert package / "instructions.md" == INSTRUCTIONS
    assert Settings.from_env({}).instructions == INSTRUCTIONS
    assert INSTRUCTIONS.is_file()
