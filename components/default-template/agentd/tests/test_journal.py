"""The journal of the machine gets the level of each log line. It tells about an error,
and never what a person or a model wrote."""

from __future__ import annotations

import asyncio
import io
import logging
import sys
from collections.abc import Iterator
from typing import Any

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

from agent_cli.channel import ChannelError
from agent_cli.history import History
from agent_cli.journal import JournalFormatter, log_cause
from agent_cli.settings import Settings

__all__ = ["_fast", "settings"]

SECRET = "the-private-words"
BODY = {"error": {"message": f"bad input: {SECRET}", "type": "invalid_request_error"}}


@pytest.mark.parametrize(
    ("level", "prefix"),
    [
        (logging.DEBUG, "<7>"),
        (logging.INFO, "<6>"),
        (logging.WARNING, "<4>"),
        (logging.ERROR, "<3>"),
        (logging.CRITICAL, "<3>"),
    ],
)
def test_each_line_has_the_level_of_the_journal(level: int, prefix: str) -> None:
    try:
        raise ValueError("bad")  # noqa: TRY301 - the test needs a traceback
    except ValueError:
        info = sys.exc_info()
    record = logging.LogRecord("a", level, __file__, 1, "one\ntwo", None, info)
    lines = JournalFormatter("%(message)s").format(record).split("\n")
    assert len(lines) > 3
    assert all(line.startswith(prefix) for line in lines)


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


@pytest.mark.parametrize("kind", ["message", "event", "invocation"])
@pytest.mark.parametrize("status", [400, 401, 500])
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


async def test_a_refused_call_of_the_channel_shows_its_code(
    settings: Settings, journal: io.StringIO
) -> None:
    fake = FakeChannel()
    fake.refuse["POST /messages"] = (400, "bad_request")
    fake.put("message", {"text": "Hi"})
    async with _running(settings, fake, FakeModel(lambda *_: SECRET)):
        await _until(lambda: "ChannelError 400 bad_request" in _new(journal))


def test_a_history_that_does_not_parse_shows_no_part_of_it(
    settings: Settings, journal: io.StringIO
) -> None:
    settings.state.mkdir()
    (settings.state / "context.json").write_text(f'[{{"kind": "{SECRET}"}}]')
    assert History(settings.state).load() == []
    assert "ValidationError" in _new(journal)


@pytest.mark.parametrize(
    ("err", "text"),
    [
        (ChannelError("conflict", SECRET, 409), "ChannelError 409 conflict"),
        (ModelHTTPError(400, "m", BODY), "ModelHTTPError 400 invalid_request_error"),
        (ModelHTTPError(400, "m", {"error": SECRET + " x"}), "ModelHTTPError 400"),
        (ModelHTTPError(400, "m", {"error": {"code": "a b"}}), "ModelHTTPError 400"),
        (OSError(28, "No space", SECRET), "OSError No space"),
        (ValueError(SECRET), "ValueError"),
    ],
)
def test_the_words_of_a_cause(err: Any, text: str) -> None:
    assert log_cause(err) == text
