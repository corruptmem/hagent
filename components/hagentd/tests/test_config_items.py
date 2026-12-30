"""TASK-290: the content of an automation: the checks, the digest, the
difference that a person sees and the names in it."""

from __future__ import annotations

import math
import time
from typing import Any

import pytest
from hagent_app.ha.config_items import (
    MAX_BYTES,
    ContentError,
    diff,
    digest,
    names,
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


def test_the_content_has_no_id() -> None:
    assert parse({"id": "mine", **NIGHT}, "mine") == NIGHT
    # An automation that HA has can have no name.
    assert parse({"triggers": [], "actions": []}, "mine") == {
        "triggers": [],
        "actions": [],
    }


def test_the_digest_ignores_the_id_and_the_order_that_ha_makes() -> None:
    other = {"actions": NIGHT["actions"], "id": "1", **NIGHT}
    assert digest(other) == digest(NIGHT)
    assert digest(None) is None
    for change in ({"alias": "Day"}, {"mode": "single"}):
        assert digest({**NIGHT, **change}) != digest(NIGHT)
    # HA renders the variables in their order.
    one = {**NIGHT, "variables": {"a": 1, "b": 2}}
    two = {**NIGHT, "variables": {"b": 2, "a": 1}}
    assert digest(one) != digest(two)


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


def test_the_yaml_shows_a_template_as_a_block() -> None:
    text = to_yaml({**NIGHT, "variables": {"t": "{% if x %}\n  1\n{% endif %}"}})
    assert "t: |-\n" in text
    # The same object two times gives no alias.
    shared = {"entity_id": "light.hall"}
    assert "&id" not in to_yaml({**NIGHT, "actions": [shared, shared]})


def test_the_difference_shows_each_change() -> None:
    new = {**NIGHT, "actions": [{**NIGHT["actions"][0], "action": "light.turn_off"}]}
    lines = diff(NIGHT, new)
    assert ("-", "- action: light.turn_on") in lines
    assert ("+", "- action: light.turn_off") in lines
    assert (" ", "actions:") in lines
    assert {mark for mark, _ in diff(None, NIGHT)} == {"+"}
    assert {mark for mark, _ in diff(NIGHT, None)} == {"-"}


def test_a_gap_says_how_many_lines_are_equal() -> None:
    many = [{"action": f"light.a{i}"} for i in range(40)]
    old = {**NIGHT, "actions": many}
    lines = diff(old, {**old, "alias": "Day"})
    gaps = [text for mark, text in lines if mark == "@"]
    shown = [line for line in lines if line[0] != "@"]
    total = len(to_yaml(old).splitlines())
    hidden = sum(int(g.split()[0]) for g in gaps)
    assert hidden + len([m for m, _ in shown if m != "+"]) == total


def test_a_large_difference_ends_soon_and_cuts_nothing() -> None:
    old = {**NIGHT, "actions": [{"a": 1}] * 7000}
    new = {**NIGHT, "actions": [{"a": 2}] * 7000}
    start = time.monotonic()
    lines = diff(old, new)
    assert time.monotonic() - start < 10
    assert len([m for m, _ in lines if m == "+"]) == len(to_yaml(new).splitlines())
    assert len([m for m, _ in lines if m == "-"]) == len(to_yaml(old).splitlines())


def test_the_names_in_the_content() -> None:
    config = {
        "alias": "Night",
        "triggers": [{"trigger": "state", "entity_id": ["binary_sensor.new"]}],
        "conditions": "{{ is_state('lock.front', 'locked') and 1.5 > x.y }}",
        "actions": [
            {"action": "light.turn_on", "target": {"area_id": "kitchen"}},
            {"service": "script.night", "data": {"message": "see example.com"}},
            {"device_id": "abc", "type": "turn_off"},
            {"action": "notify.phone", "data": {"actions": [{"action": "OPEN"}]}},
        ],
    }
    found = names(config, {"lock.front", "light.hall"}.__contains__)
    assert found == {
        # The one of a key, also when HA does not have it, and the one of a
        # template, when HA has it.
        "entities": ["binary_sensor.new", "lock.front"],
        "services": ["light.turn_on", "notify.phone", "script.night"],
        "devices": ["abc"],
        "areas": ["kitchen"],
        "floors": [],
        "labels": [],
        "blueprint": None,
        "templates": True,
    }
    blueprint = {"alias": "B", "use_blueprint": {"path": "a/b.yaml", "input": {}}}
    assert names(blueprint, lambda _: False)["blueprint"] == "a/b.yaml"
    assert names(blueprint, lambda _: False)["templates"] is False
