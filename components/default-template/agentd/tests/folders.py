"""The main session of a test, with no lock: a test opens it more than once."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from pydantic_ai.models import Model

from agent_cli.channel import Channel
from agent_cli.settings import Settings
from agent_cli.store import InboxFiles, Session
from agent_cli.turns import Turns


def main_folder(settings: Settings) -> Path:
    return settings.state / "sessions" / "main"


def inbox_folder(settings: Settings) -> Path:
    return settings.state / "inboxes" / "default"


def main_turns(
    settings: Settings, channel: Channel, models: Callable[[str], Model]
) -> Turns:
    session = Session(main_folder(settings))
    return Turns(settings, channel, models, session, InboxFiles(inbox_folder(settings)))
