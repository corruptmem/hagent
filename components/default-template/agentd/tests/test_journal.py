"""The journal of the machine gets the level of each log line. It tells about an error,
and never what a person or a model wrote."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Iterator

import pytest
from fake_channel import FakeChannel
from pydantic_ai import ModelHTTPError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import (
    FakeModel,
    Reply,
    _fast,
    _returned,
    _running,
    _until,
    settings,
)
from test_record import _steps, _turns

from agent_cli.journal import JournalFormatter
from agent_cli.settings import Settings

__all__ = ["_fast", "settings"]

SECRET = "the-private-words"
BODY = {"error": {"message": f"bad input: {SECRET}", "type": "invalid_request_error"}}


@pytest.fixture
def journal() -> Iterator[io.StringIO]:
    """What the unit of the agent writes."""
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(JournalFormatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    level = root.level
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    yield out
    root.removeHandler(handler)
    root.setLevel(level)


@pytest.mark.parametrize("kind", ["message", "invocation"])
@pytest.mark.parametrize("status", [400])
async def test_the_body_of_an_error_stays_out_of_the_journal(
    settings: Settings, journal: io.StringIO, kind: str, status: int
) -> None:
    """The first call of a run fails, and then a later one."""
    fake = FakeChannel()

    def later(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            return {"shell": {"command": "true"}}
        return ModelHTTPError(status, "m", BODY)

    def first(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        return ModelHTTPError(status, "m", BODY)

    for script in (first, later):
        fake.put(kind, {"text": f"Work. {SECRET}"})
        async with _running(settings, fake, FakeModel(script)):
            async with asyncio.timeout(15):
                await _until(lambda: f"{status} invalid_request_error" in _new(journal))
                # The folder of the turn has the cause.
                await _until(lambda: SECRET in _reason(settings))
        _new(journal)
        journal.truncate(0)


def _reason(settings: Settings) -> str:
    return str(_steps(_turns(settings)[-1])[-1].get("reason"))


def _new(journal: io.StringIO) -> str:
    text = journal.getvalue()
    assert SECRET not in text
    return text


async def test_the_journal_names_the_item_and_the_place(
    settings: Settings, journal: io.StringIO
) -> None:
    fake = FakeChannel()
    item = fake.put("event", {"text": "Work."}, cause="agent")

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        raise ValueError(SECRET)

    async with _running(settings, fake, FakeModel(script)):
        await _until(lambda: f"{item} (event) failed: ValueError" in _new(journal))
        await _until(lambda: "agent_cli/turns.py:" in _new(journal))
        assert " in script" in _new(journal)
    assert all(line.startswith("<") for line in journal.getvalue().splitlines())
