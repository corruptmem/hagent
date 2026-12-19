"""TASK-256: the paths of the /hagent layout, and of the layout before it in a
machine of an older image until its next start."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from hagent_agent.settings import METADATA, Settings, metadata_dir
from hagent_runner import channel as runner_channel

# ``hagent_machine.channel`` is also a function of the package.
machine_channel = importlib.import_module("hagent_machine.channel")


def test_the_defaults_are_the_paths_below_hagent() -> None:
    assert machine_channel.SOCKET == "/hagent/ipc/hagent.sock"
    assert runner_channel.DEFAULT_SOCKET == "/hagent/ipc/hagent.sock"
    assert Path("/hagent/run") == METADATA
    assert Settings().metadata == METADATA


@pytest.mark.parametrize("module", ["machine", "runner"])
def test_the_socket_of_the_old_layout_counts_only_without_the_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: str
) -> None:
    new, old = tmp_path / "ipc.sock", tmp_path / "old.sock"
    monkeypatch.delenv("HAGENT_SOCKET", raising=False)
    if module == "machine":
        monkeypatch.setattr(machine_channel, "SOCKET", str(new))
        monkeypatch.setattr(machine_channel, "OLD_SOCKET", str(old))
        find = machine_channel.default_socket
    else:
        monkeypatch.setattr(runner_channel, "DEFAULT_SOCKET", str(new))
        monkeypatch.setattr(runner_channel, "OLD_SOCKET", str(old))
        find = runner_channel.socket_path
    # Neither: the new path, so an error names it.
    assert find() == str(new)
    old.touch()
    assert find() == str(old)
    new.touch()
    assert find() == str(new)
    # The env file of either layout names its socket.
    monkeypatch.setenv("HAGENT_SOCKET", "/elsewhere.sock")
    assert find() == "/elsewhere.sock"


def test_the_metadata_of_the_old_layout_counts_only_without_the_new_one(
    tmp_path: Path,
) -> None:
    new, old = tmp_path / "hagent" / "run", tmp_path / "hagent"
    assert metadata_dir(new, old) == new
    old.mkdir()
    (old / "brief.md").write_text("Keep the house cool.")
    assert metadata_dir(new, old) == old
    new.mkdir()
    assert metadata_dir(new, old) == new
    assert Settings.from_env({"HAGENT_AGENT_METADATA": "/x"}).metadata == Path("/x")
