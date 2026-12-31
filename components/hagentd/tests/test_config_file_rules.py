"""The rules, the difference and the warnings of the config files of HA
(TASK-300). The integration runs the same cases of the rules."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hagent_app.ha.config_files import (
    FileError,
    change_digest,
    check_content,
    digest,
    file_diff,
    parse_path,
    warnings_of,
)

RULES = json.loads(
    (Path(__file__).resolve().parents[3] / "docs" / "config-file-rules.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("write", [False, True])
def test_paths(write: bool) -> None:
    for case in RULES["paths"]:
        code = None
        try:
            parse_path(case["path"], write=write)
        except FileError as err:
            code = err.code
        assert code == case["write" if write else "read"], case


def test_contents() -> None:
    for case in RULES["contents"]:
        parts = parse_path(case["path"])
        try:
            found = check_content(parts, case["new"], case["old"])
        except FileError as err:
            assert err.code == case["code"], case
        else:
            assert case["code"] is None, case
            assert sorted("/".join(t) for t in found) == case["targets"]


def shown(old: str | None, new: str | None) -> list[str]:
    return [f"{line['mark']}{line['text']}" for line in file_diff(old, new)]


def test_the_difference_cuts_nothing() -> None:
    old = "".join(f"line{n}: {n}\n" for n in range(5000))
    new = old.replace("line2500: 2500\n", "line2500: x\n")
    assert shown(old, new) == [
        "@2497 equal lines",
        " line2497: 2497",
        " line2498: 2498",
        " line2499: 2499",
        "-line2500: 2500",
        "+line2500: x",
        " line2501: 2501",
        " line2502: 2502",
        " line2503: 2503",
        "@2496 equal lines",
    ]
    assert shown(None, "a: 1\nb: 2\n") == ["+a: 1", "+b: 2"]
    assert shown("a: 1\n", None) == ["-a: 1"]


def test_the_difference_shows_what_a_person_cannot_see() -> None:
    assert shown("a: 1\n", "a: 1\r\n") == ["-a: 1", "+a: 1[U+000D]"]
    assert shown("a: 1\n", "a: 1") == ["-a: 1", "+a: 1[U+: no line end]"]
    assert shown("a: x\n", "a: x\u202e\n") == ["-a: x", "+a: x[U+202E]"]
    # A text cannot look like a mark, and no other line end hides a line.
    assert shown("", "a: '[U+: no line end]'\n") == ["+a: '[U+005B]U+: no line end]'"]
    assert shown("", "# x\x85shell_command:\n") == ["+# x[U+0085]shell_command:"]


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("  password: hunter2", ["secret"]),
        ("  api_key: 'abc'", ["secret"]),
        ("  access_token: eyJhbGciOiJI.eyJzdWIiOiIx", ["secret"]),
        ("  resource: http://me:pw@example.com/x", ["secret"]),
        ("  Authorization: Bearer abcdefgh1234", ["secret"]),
        ("  url: 'https://example.com/a?token=abc'", ["secret"]),
        ("  key: 4f1c9a0be7d2435f8a6b1c2d3e4f5a6b", ["secret"]),
        ("  password: !secret mqtt", ["uses_secret"]),
        ("  password: !include x.yaml", []),
        ("shell_command:", ["runs"]),
        ("  - platform: command_line", ["runs"]),
        ("  - action: rest_command.send", ["runs"]),
        ("  name: Kitchen light", []),
        ("  entity_id: sensor.living_room_temperature_2_battery_level", []),
        ("  state: \"{{ states('sensor.very_long_name_of_a_sensor_12') }}\"", []),
        ("  token:", []),
    ],
)
def test_warnings(line: str, found: list[str]) -> None:
    assert warnings_of(line) == found


def test_the_digest_of_a_change_names_each_part() -> None:
    one = [("a.yaml", digest("1"), digest("2")), ("b.yaml", None, digest("3"))]
    assert change_digest(one) == change_digest(one[::-1])
    others = [
        [("a.yaml", digest("1"), digest("2"))],
        [("a.yaml", digest("1"), digest("2")), ("b.yaml", digest("3"), None)],
        [("a.yaml", digest("0"), digest("2")), ("b.yaml", None, digest("3"))],
        [("a.yaml", digest("1"), digest("2")), ("c.yaml", None, digest("3"))],
    ]
    assert len({change_digest(o) for o in [one, *others]}) == 5
