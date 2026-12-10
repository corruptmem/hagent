"""Tests of ``json_text``: the JSON text of the stores and APIs is always
valid JSON (review-66.5 S1)."""

from __future__ import annotations

import json
from typing import Any

import pytest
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


@pytest.mark.parametrize(
    ("value", "count"),
    [
        ({"a": [1, -2.5e-10, None, True], "b{[,": 'x \\ "]}" é'}, 9),
        ([], 1),
        ("[[[[", 1),
        ("\\", 1),
        (["", {}, "a\\"], 4),
    ],
)
def test_the_count_reads_only_the_values(value: Any, count: int) -> None:
    for ascii_only in (True, False):
        raw = json.dumps(value, ensure_ascii=ascii_only).encode()
        assert json_text.count_values(raw) == count
        assert json_text.loads_bounded(raw) == value
        with pytest.raises(json_text.JsonLimitError):
            json_text.count_values(raw, count - 1)


@pytest.mark.parametrize(
    "raw",
    [b"", b"{", b'"a', b"]", b"[NaN]", b"\xff", b"[1,]", '{"a":1}'.encode("utf-16")],
)
def test_a_bad_text_is_a_value_error(raw: bytes) -> None:
    with pytest.raises(ValueError):
        json_text.loads_bounded(raw)


def test_the_limits_of_a_json_text() -> None:
    deep = json_text.MAX_DEPTH
    assert json_text.loads_bounded(b"[" * deep + b"]" * deep)
    for raw in (
        b"[" * (deep + 1) + b"]" * (deep + 1),
        b"1" * (json_text.MAX_NUMBER + 1),
        b"[" + b"0," * json_text.MAX_VALUES + b"0]",
    ):
        with pytest.raises(json_text.JsonLimitError):
            json_text.loads_bounded(raw)
