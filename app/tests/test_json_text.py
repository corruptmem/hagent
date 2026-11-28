"""Tests of ``json_text``: the JSON text of the stores and APIs is always
valid JSON (review-66.5 S1)."""

from __future__ import annotations

import json

from hagent_app import json_text


def test_a_finite_value_is_the_same_as_json_dumps() -> None:
    value = {"b": [1, 2.5, None, "x"], "a": {"c": True}}
    assert json_text.dumps(value, sort_keys=True) == json.dumps(value, sort_keys=True)


def test_each_non_finite_number_becomes_null() -> None:
    value = {"x": float("nan"), "y": [float("inf"), (float("-inf"), 1.5)]}
    text = json_text.dumps(value, sort_keys=True)
    assert json.loads(text) == {"x": None, "y": [None, [None, 1.5]]}
    # Strict parsers accept the text.
    json.loads(text, parse_constant=lambda name: (_ for _ in ()).throw(ValueError))


def test_the_keyword_arguments_pass_through() -> None:
    text = json_text.dumps(
        {"é": float("nan"), "d": object()}, ensure_ascii=False, default=lambda _: "obj"
    )
    assert json.loads(text) == {"é": None, "d": "obj"}
