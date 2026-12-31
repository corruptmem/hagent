"""TASK-290: the content of an automation: the checks, the digest, the
difference that a person sees and the names in it."""

from __future__ import annotations

import math
from typing import Any

import pytest
from hagent_app.ha.config_items import (
    MAX_BYTES,
    ContentError,
    diff,
    parse,
    shows_change,
    to_yaml,
    visible,
)

NIGHT: dict[str, Any] = {
    "alias": "Night",
    "triggers": [{"trigger": "sun", "event": "sunset"}],
    "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}],
}


def nested(depth: int) -> dict[str, Any]:
    value: Any = "x"
    for _ in range(depth):
        value = [value]
    return {**NIGHT, "variables": value}


@pytest.mark.parametrize(
    ("value", "ident", "text"),
    [
        (None, None, "must be an object"),
        ({}, None, "must be an object"),
        ([NIGHT], None, "must be an object"),
        ({**NIGHT, "id": "x"}, None, "leave out the field id"),
        ({**NIGHT, "id": "other"}, "mine", "does not name the item"),
        ({**NIGHT, "alias": ""}, None, "alias must be"),
        ({k: v for k, v in NIGHT.items() if k != "alias"}, None, "alias must be"),
        ({**NIGHT, "alias": 3}, "mine", "alias must be"),
        ({**NIGHT, "alias": "x" * 256}, None, "alias must be"),
        ({**NIGHT, "max": math.inf}, None, "not finite"),
        ({**NIGHT, "description": "\ud800"}, None, "lone surrogate"),
        ({**NIGHT, "description": "x" * MAX_BYTES}, None, "the limit is"),
        (nested(60), None, "levels deep"),
    ],
)
def test_content_that_the_app_refuses(value: Any, ident: str | None, text: str) -> None:
    with pytest.raises(ContentError, match=text):
        parse(value, ident)


def test_a_person_sees_each_hidden_character() -> None:
    assert visible("a\u202eb\u200bc\x00\u2028d\te\n") == (
        "a[U+202E]b[U+200B]c[U+0000][U+2028]d\te\n"
    )
    text = to_yaml({**NIGHT, "alias": "Night\u202eoff"})
    assert "Night[U+202E]off" in text
    assert "\u202e" not in text
    # A normal name stays as it is.
    assert "Küche 🌙" in to_yaml({**NIGHT, "alias": "Küche 🌙"})


def test_two_different_texts_never_look_the_same() -> None:
    literal, hidden = "Hello[U+200B]world", "Hello\u200bworld"
    texts = [
        literal,
        hidden,
        visible(literal),
        "a b",
        "a\u00a0b",
        "a\u3164b",
        "a\ufe0fb",
    ]
    assert len({visible(t) for t in texts}) == len(texts)
    assert visible("[U] [1] U+200B") == "[U] [1] U+200B"
    old, new = ({"alias": "A", "description": t} for t in (literal, hidden))
    assert shows_change(diff(old, new))
    assert not shows_change(diff(old, old))


def test_the_difference_shows_each_change() -> None:
    new = {**NIGHT, "actions": [{**NIGHT["actions"][0], "action": "light.turn_off"}]}
    lines = diff(NIGHT, new)
    assert ("-", "- action: light.turn_on") in lines
    assert ("+", "- action: light.turn_off") in lines
    assert (" ", "actions:") in lines
    assert {mark for mark, _ in diff(None, NIGHT)} == {"+"}
    assert {mark for mark, _ in diff(NIGHT, None)} == {"-"}


def test_a_large_difference_cuts_nothing() -> None:
    old = {**NIGHT, "actions": [{"a": 1}] * 7000}
    new = {**NIGHT, "actions": [{"a": 2}] * 7000}
    lines = diff(old, new)
    assert len([m for m, _ in lines if m == "+"]) == len(to_yaml(new).splitlines())
    assert len([m for m, _ in lines if m == "-"]) == len(to_yaml(old).splitlines())
