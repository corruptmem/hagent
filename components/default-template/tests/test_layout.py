"""The files and folders of hagent that the agent uses, and its own files."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

import hagent_agent
from hagent_agent.settings import INSTRUCTIONS, METADATA, Settings

# ``hagent_machine.channel`` is also a function of the package.
machine_channel = importlib.import_module("hagent_machine.channel")


def test_the_defaults_are_the_paths_below_hagent() -> None:
    assert machine_channel.SOCKET == "/hagent/ipc/hagent.sock"
    assert Path("/hagent/run") == METADATA
    assert Settings().metadata == METADATA
    assert Settings.from_env({"HAGENT_AGENT_METADATA": "/x"}).metadata == Path("/x")


def test_the_env_file_can_name_another_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HAGENT_SOCKET", raising=False)
    assert machine_channel.default_socket() == machine_channel.SOCKET
    monkeypatch.setenv("HAGENT_SOCKET", "/elsewhere.sock")
    assert machine_channel.default_socket() == "/elsewhere.sock"


def test_the_instructions_are_a_file_of_this_repository() -> None:
    """A machine can hold ``/etc/hagent-agent/instructions.md`` of an older
    image. The agent must not read it."""
    package = Path(hagent_agent.__file__).parent
    assert package / "instructions.md" == INSTRUCTIONS
    assert Settings.from_env({}).instructions == INSTRUCTIONS
    assert INSTRUCTIONS.is_file()
