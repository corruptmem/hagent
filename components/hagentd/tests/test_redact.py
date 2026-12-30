"""The one filter for the secrets of the app (TASK-292.32)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import hagent_app
import pytest
from hagent_app.chat.component import ChatComponent
from hagent_app.pins.component import PinsComponent
from hagent_app.redact import REDACTED, clean, dumps_clean

SOURCE = Path(hagent_app.__file__).parent
DATA = {"trace_id": "0af7651916cd43dd", "count": 11, "error": None}


@pytest.mark.parametrize("short", ["", "1", "a", "null", "1234567"])
def test_a_short_value_changes_no_answer(short: str) -> None:
    assert json.loads(dumps_clean(DATA, [short])) == DATA


@pytest.mark.parametrize("secret", ["plain-key", 'a"\\é long', "line one\nline two"])
def test_no_form_of_a_secret_stays(secret: str) -> None:
    found = json.loads(dumps_clean({"text": f"x {secret} y", "n": 1}, [secret]))
    assert found == {"text": f"x {REDACTED} y", "n": 1}
    assert clean(f"x {secret} y", [secret]) == f"x {REDACTED} y"


def test_a_secret_in_a_longer_one_does_not_break_it() -> None:
    assert clean("abcdefgh-1234", ["abcdefgh", "abcdefgh-1234"]) == REDACTED


def test_no_other_module_has_a_filter_of_its_own() -> None:
    """A second copy can lack a rule of the first one."""
    own = re.compile(
        r"""["']\[redacted\]["']|["']\*\*\*["'],?\s*\)$|MIN_SECRET\w* = """
        r"""|\.replace\([^)]*(secret|REDACTED)""",
        re.MULTILINE,
    )
    found = {
        str(path.relative_to(SOURCE))
        for path in SOURCE.rglob("*.py")
        if own.search(path.read_text())
    }
    # ``link/secret.py`` has the shortest link secret that the app accepts.
    assert found == {"redact.py", "link/secret.py"}


def test_the_chat_and_the_pins_use_the_same_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = ChatComponent.__new__(ChatComponent)
    monkeypatch.setattr(chat, "_secrets", lambda: ["1", "plain-key"], raising=False)
    pins = PinsComponent.__new__(PinsComponent)
    monkeypatch.setattr(pins, "_chat", chat, raising=False)
    assert pins.redact("1 plain-key") == f"1 {REDACTED}"
