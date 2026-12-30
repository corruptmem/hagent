"""The one filter for the secrets of the app (TASK-292.32)."""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import hagent_app
import pytest
from hagent_app.chat.component import ChatComponent
from hagent_app.machine.component import MachineComponent
from hagent_app.pins.component import PinsComponent
from hagent_app.redact import REDACTED, clean, dumps_clean, forms, scrub_json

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


@pytest.mark.parametrize(
    "secret", ["12345678", 'abcdefg"', "nabcdefg", "\\nabcdefg", "u00e9abc", "false,12"]
)
def test_the_answer_stays_json_with_each_secret(secret: str) -> None:
    """``settings.keys.check_key`` accepts each of these keys. The filter reads the
    strings only: a number of the app is no secret."""
    data = {
        "count": 12345678,
        "share": 0.12345678,
        "near": "abcdefg",
        "line": "\nabcdefg \u00e9abc",
        "on": [False, 12],
        "text": f"x {secret} y",
        "json": json.dumps({"k": secret}),
        secret: 1,
    }
    want = {
        **{k: v for k, v in data.items() if k != secret},
        "text": f"x {REDACTED} y",
        "json": json.dumps({"k": REDACTED}),
        REDACTED: 1,
    }
    assert json.loads(dumps_clean(data, [secret])) == want
    for ascii_only in (True, False):
        raw = json.dumps(data, ensure_ascii=ascii_only).encode()
        assert json.loads(scrub_json(raw, forms([secret]))) == want


def test_an_answer_with_no_secret_stays_the_same_bytes() -> None:
    raw = b'{"a": "\\u00e9", "b":  [1.50, "\xc3\xa9"]}'
    assert scrub_json(raw, forms(["plain-key"])) is raw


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


def test_the_machine_gives_its_logs_and_notes_the_secrets_of_now() -> None:
    machine = MachineComponent.__new__(MachineComponent)
    known = machine._known_secrets
    machine.secrets = lambda: ["plain-key"]
    assert list(known()) == ["plain-key"]
    source = inspect.getsource(MachineComponent)
    assert "secrets=self._known_secrets" in source
    assert "NoteApi(self._note_parts, self._known_secrets)" in source


def test_the_chat_and_the_pins_use_the_same_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = ChatComponent.__new__(ChatComponent)
    monkeypatch.setattr(chat, "_secrets", lambda: ["1", "plain-key"], raising=False)
    pins = PinsComponent.__new__(PinsComponent)
    monkeypatch.setattr(pins, "_chat", chat, raising=False)
    assert pins.redact("1 plain-key") == f"1 {REDACTED}"
