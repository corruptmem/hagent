"""The HA token stays out of the log and of child processes.

The app gets a long-lived HA token in ``HAGENT_HA_TOKEN`` (TASK-209.1).
These tests prove that the app redacts the token in the log output, removes
it from its own process environment after the start, and never gives it to a
git command.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
from pathlib import Path

import hagent_app.__main__ as app_main
import pytest
from hagent_app.config import Config
from hagent_app.logredact import redact_logs, scrub_environment
from hagent_app.redact import REDACTED
from hagent_app.repos.git import Git

TOKEN = "eyJhbGciOiJIUzI1NiJ9.standalone-test-token.c2lnbmF0dXJl"


@pytest.fixture
def token_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HAGENT_HA_TOKEN", TOKEN)
    monkeypatch.setenv("HAGENT_HA_URL", "ws://ha.invalid/api/websocket")


def _captured_logger() -> tuple[logging.Logger, io.StringIO]:
    parent = logging.getLogger("token_safety_test")
    parent.handlers.clear()
    parent.propagate = False
    parent.setLevel(logging.DEBUG)
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    parent.addHandler(handler)
    return parent, out


def test_the_log_output_never_holds_the_token() -> None:
    parent, out = _captured_logger()
    redact_logs([TOKEN], logger=parent)
    child = logging.getLogger("token_safety_test.child")
    child.info("in the message %s", "x" + TOKEN + "x")
    child.warning("in an argument: %s", {"Authorization": f"Bearer {TOKEN}"})
    error = RuntimeError("auth failed for " + TOKEN)
    try:
        raise error
    except RuntimeError:
        child.exception("in a traceback")
    text = out.getvalue()
    assert TOKEN not in text
    assert text.count(REDACTED) == 3
    assert "in a traceback" in text
    assert "RuntimeError" in text


def test_a_second_redaction_keeps_the_first_secret() -> None:
    parent, out = _captured_logger()
    redact_logs([TOKEN], logger=parent)
    redact_logs(["another-secret-value"], logger=parent)
    parent.info("%s %s", TOKEN, "another-secret-value")
    assert TOKEN not in out.getvalue()
    assert "another-secret-value" not in out.getvalue()


def test_the_log_output_never_holds_a_secret_of_a_program() -> None:
    parent, out = _captured_logger()
    redact_logs([], logger=parent)
    for kind in ("at", "rt", "pat"):
        parent.info("Bearer hagent_%s_Ab-_%s.", kind, "x" * 40)
    text = out.getvalue()
    assert "xxx" not in text
    assert text.count(REDACTED) == 3


def test_a_short_value_is_not_redacted() -> None:
    parent, out = _captured_logger()
    redact_logs(["x"], logger=parent)
    parent.info("box")
    assert "box" in out.getvalue()


def test_scrub_removes_the_token_variable() -> None:
    env = {"HAGENT_HA_TOKEN": TOKEN, "TZ": "UTC"}
    scrub_environment(env)
    assert env == {"TZ": "UTC"}


@pytest.mark.usefixtures("token_env")
def test_the_app_removes_the_token_from_its_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HAGENT_DATA_DIR", str(tmp_path))
    seen: dict[str, object] = {}

    class FakeApp:
        stop_requested_at: float | None = None

        def __init__(self, config: Config) -> None:
            seen["token"] = config.ha_token

        async def run(self, _stop: asyncio.Event, after_start: object = None) -> None:
            del after_start
            seen["environ"] = dict(os.environ)

    monkeypatch.setattr(app_main, "App", FakeApp)
    root = logging.getLogger()
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    root.addHandler(handler)
    # _main changes the root level and wraps the formatter of each root
    # handler. Restore both, so that later tests see the old logging.
    level = root.level
    formatters = [(h, h.formatter) for h in root.handlers]
    try:
        asyncio.run(app_main._main())
        logging.getLogger("hagent_app.test").warning("token %s", TOKEN)
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
        for each, formatter in formatters:
            each.setFormatter(formatter)
    assert seen["token"] == TOKEN
    environ = seen["environ"]
    assert isinstance(environ, dict)
    assert TOKEN not in environ.values()
    assert "HAGENT_HA_TOKEN" not in os.environ
    assert TOKEN not in out.getvalue()


@pytest.mark.usefixtures("token_env")
def test_a_git_command_does_not_get_the_token(tmp_path: Path) -> None:
    env = Git(tmp_path / "git", tmp_path / "home").environment()
    assert TOKEN not in env.values()
