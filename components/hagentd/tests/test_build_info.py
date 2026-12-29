"""The version and the build data of the app (TASK-285)."""

from __future__ import annotations

from pathlib import Path

import pytest
from hagent_app.build_info import (
    COMMIT_ENV,
    TIME_ENV,
    VERSION_FILE,
    BuildInfo,
    read_build_info,
)

ROOT = Path(__file__).resolve().parents[3]


def _read(tmp_path: Path, version: str | None = "0.6.0\n", **env: str) -> BuildInfo:
    path = tmp_path / "VERSION"
    if version is not None:
        path.write_text(version, encoding="utf-8")
    names = {"commit": COMMIT_ENV, "time": TIME_ENV}
    return read_build_info({names[k]: v for k, v in env.items()}, path)


def test_the_version_file_is_the_one_of_the_repository() -> None:
    assert VERSION_FILE == ROOT / "VERSION"
    assert read_build_info({}).version == VERSION_FILE.read_text().strip()


def test_a_build_gives_all_values(tmp_path: Path) -> None:
    found = _read(tmp_path, commit="1a2b3c4d", time="2026-12-29T14:20:00Z")
    assert found == BuildInfo("0.6.0", "1a2b3c4d", "2026-12-29T14:20:00+00:00")


def test_a_source_run_has_only_the_version(tmp_path: Path) -> None:
    assert _read(tmp_path) == BuildInfo("0.6.0")
    # The image sets each variable, also when the build gave no value.
    assert _read(tmp_path, commit="", time="") == BuildInfo("0.6.0")


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("1a2b3c4", "1a2b3c4"),
        ("1a2b3c4d" * 5, "1a2b3c4d"),
        ("1a2b3c4d" * 5 + "-dirty", "1a2b3c4d-dirty"),
        (" 1a2b3c4d\n", "1a2b3c4d"),
        ("1a2b3c", None),
        ("main", None),
        ("1A2B3C4D", None),
        ("1a2b3c4d-modified", None),
        ("<script>alert(1)</script>", None),
    ],
)
def test_the_commit(tmp_path: Path, value: str, shown: str | None) -> None:
    assert _read(tmp_path, commit=value).commit == shown


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("2026-12-29T16:20:00+02:00", "2026-12-29T14:20:00+00:00"),
        ("2026-12-29T14:20:00.5+00:00", "2026-12-29T14:20:00+00:00"),
        # No time zone: the app cannot know the time.
        ("2026-12-29T14:20:00", None),
        ("2026-12-29", None),
        ("yesterday", None),
        ("0001-01-01T00:00:00+01:00", None),
    ],
)
def test_the_build_time(tmp_path: Path, value: str, shown: str | None) -> None:
    assert _read(tmp_path, time=value).built_at == shown


@pytest.mark.parametrize("version", [None, "", "0.6", "next\n", "0.6.0\n0.6.1\n"])
def test_a_bad_version_file_gives_no_version(
    tmp_path: Path, version: str | None
) -> None:
    assert _read(tmp_path, version).version is None


def test_a_version_file_that_is_not_text(tmp_path: Path) -> None:
    (tmp_path / "VERSION").write_bytes(b"\xff\xfe")
    assert read_build_info({}, tmp_path / "VERSION").version is None
