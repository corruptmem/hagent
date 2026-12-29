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
    [
        b"",
        b"{",
        b'"a',
        b"]",
        b"[NaN]",
        b"\xff",
        b"[1,]",
        '{"a":1}'.encode("utf-16"),
        '{"a":1}'.encode("utf-16-le"),
    ],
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


def test_a_byte_order_mark_of_utf_8_is_no_error() -> None:
    raw = '{"a": "é"}'.encode("utf-8-sig")
    assert json_text.loads_bounded(raw) == json.loads(raw) == {"a": "é"}


@pytest.mark.parametrize(
    ("raw", "size"),
    [
        (b"[]", 1),  # the bracket
        (b'[{"a": [1, "]}"]}, {"b": 2}]', len(b'{"a": [1, "]}"]}')),
        (b'[1, "a,b,c", {}]', len(b'"a,b,c"')),
        ('[{}, {"é": [[]]}]'.encode(), len('{"é": [[]]}'.encode())),
    ],
)
def test_the_longest_item_of_an_array(raw: bytes, size: int) -> None:
    assert json_text.longest_item(raw) == size


@pytest.mark.parametrize("unit", ["a", "\\n", '\\"', "\\\\", "\\u0001", "é"])
@pytest.mark.parametrize("count", [255, 256, 257, 1024, 300_000])
def test_a_long_string_is_one_value(unit: str, count: int) -> None:
    """The count reads a long string in parts."""
    text = '"' + unit * count + '"'
    raw = f"[{text}, {{{text}: [{text}]}}, 1]".encode()
    assert json_text.count_values(raw) == 7
    assert json_text.loads_bounded(raw) == json.loads(raw)
    item = f"{{{text}: [{text}]}}".encode()
    assert json_text.longest_item(raw) == len(item)


@pytest.mark.parametrize("tail", [b"", b"\\", b'\\"'])
def test_a_long_string_with_no_end_is_one_value(tail: bytes) -> None:
    raw = b'["' + b"a" * 600_000 + tail
    assert json_text.count_values(raw) == 2
    with pytest.raises(ValueError):
        json_text.loads_bounded(raw)


def test_long_space_between_two_values_is_no_value() -> None:
    raw = b"[1," + b" \n" * 100_000 + b"-2" + b"\t" * 9000 + b"]"
    assert json_text.count_values(raw) == 3
    assert json_text.loads_bounded(raw) == [1, -2]


TEXTS = [
    "plain text",
    "\x7f" * 500,
    "é" * 500,
    "€" * 500,
    "😀" * 500,
    '"\\\n\x01/\u2028',
    "a\x7fé€😀" * 200_000,
    "\ud800 a lone surrogate \udfff",
]


@pytest.mark.parametrize("text", TEXTS, ids=range(len(TEXTS)))
@pytest.mark.parametrize("ascii_only", [True, False])
def test_the_sizes_of_a_dump(text: str, ascii_only: bool) -> None:
    """The channel holds ``dump_size`` before the dump (TASK-210.31). The
    budget reserves with ``ascii_size`` (TASK-210.35)."""
    value = {"k" + text[:5]: [text, 1, -2.5, None, True, {}]}
    raw = json_text.encode(json.dumps(value, ensure_ascii=ascii_only))
    data = json_text.encode(json_text.dumps(json.loads(raw), ensure_ascii=False))
    assert json.loads(data) == value
    assert len(data) <= json_text.dump_size(len(raw), json_text.count_values(raw))
    assert json_text.ascii_size(data) == len(json.dumps(value))


@pytest.mark.parametrize(
    "raw",
    [
        b"[" + b"1e15," * 1000 + b"1]",
        b"[" + b"-1e15," * 1000 + b"1]",
        b"[" + b"1e400," * 1000 + b"1]",
        b'[{"a":1},' + b'{"":[]},' * 1000 + b"-1E-4]",
        b'["\\ud800","\\u00e9","\\/"]',
    ],
    ids=["float", "negative", "infinity", "empty", "escapes"],
)
def test_the_dump_size_is_never_too_small(raw: bytes) -> None:
    data = json_text.encode(json_text.dumps(json.loads(raw), ensure_ascii=False))
    assert len(data) <= json_text.dump_size(len(raw), json_text.count_values(raw))


def test_a_memoryview_reads_as_bytes() -> None:
    """The JSON worker gets a view of the body."""
    raw = b'\xef\xbb\xbf{"a": ["' + "é".encode() * 5000 + b'", 1]}'
    assert json_text.loads_counted(memoryview(raw)) == json_text.loads_counted(raw)


@pytest.mark.parametrize(
    "value",
    [
        [],
        {},
        "é",
        [[], {}, [[1, 2], []], "x", {"a": []}],
        [{"n": n, "é": [n] * 30} for n in range(70)],
        [[{"s": n} for n in range(50)], 1, 2, [[[[3]]]], None],
        {"result": {"sensor.a": [{"mean": 1.5}] * 45, "b": {"c": {"d": {"e": 1}}}}},
        {1: "a", None: "b"},
        {"x": [float("nan")] * 25, "y": (1, 2)},
    ],
)
def test_a_large_dump_is_the_same_text(value: Any) -> None:
    assert json_text.dumps_large(value) == json_text.dumps(value)


def test_a_large_dump_goes_to_the_encoder_in_small_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TASK-188: one call of the encoder holds the interpreter lock to its
    end. A list of rows, a list of lists of rows and the result message with
    each of them must not go there as a whole."""
    dumps, sizes = json_text.dumps, list[int]()

    def record(value: Any, **kwargs: Any) -> str:
        text = dumps(value, **kwargs)
        sizes.append(len(text))
        return text

    monkeypatch.setattr(json_text, "dumps", record)
    rows = [{"entity_id": f"sensor.n{n}", "state": "1"} for n in range(1000)]
    for value in (rows, [rows, rows], {"id": 1, "result": rows}, {"r": {"a": rows}}):
        sizes.clear()
        json_text.dumps_large(value)
        assert max(sizes) < 1200, value
