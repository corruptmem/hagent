"""The CHANGELOG fragments and the release step (TASK-96, scripts/release.py)."""

import importlib.util
import shutil
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "release", ROOT / "scripts" / "release.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = _load()

_CHANGELOG = """# Changelog

## 0.5.14

- Old entry.
"""
_CURRENT = "0.5.14\n"


def _repo(tmp_path: Path, fragments: dict[str, str]) -> Path:
    (tmp_path / "CHANGELOG.md").write_text(_CHANGELOG)
    (tmp_path / "VERSION").write_text(_CURRENT)
    changes = tmp_path / "docs" / "changes"
    changes.mkdir(parents=True)
    shutil.copy(ROOT / "docs" / "changes" / "README.md", changes / "README.md")
    for name, text in fragments.items():
        (changes / name).write_text(text)
    return tmp_path


def test_repository_changelog_and_fragments_are_valid() -> None:
    """No Unreleased section, valid fragments, matching version."""
    assert release.check(ROOT) == []


def test_release_collects_fragments_in_task_order(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "TASK-100.md": "- Third.\n",
            "TASK-96.md": "- First.\n  More text.\n",
            "TASK-96-2.md": "- Second.\n",
        },
    )
    assert release.main(["--root", str(root), "0.5.15"]) == 0
    assert (root / "CHANGELOG.md").read_text() == (
        "# Changelog\n\n## 0.5.15\n\n- First.\n  More text.\n\n- Second.\n\n"
        "- Third.\n\n## 0.5.14\n\n- Old entry.\n"
    )
    assert (root / "VERSION").read_text() == "0.5.15\n"
    assert [p.name for p in (root / "docs" / "changes").iterdir()] == ["README.md"]
    assert release.check(root) == []


@pytest.mark.parametrize(
    ("version", "fragments", "match"),
    [
        ("0.5.15", {}, "nothing to release"),
        ("0.5.14", {"TASK-1.md": "- A.\n"}, "not above"),
        ("0.5", {"TASK-1.md": "- A.\n"}, "bad version"),
        ("0.5.15", {"notes.md": "- A.\n"}, "name it after the task"),
        ("0.5.15", {"TASK-1.md": "Text.\n"}, "start with '- '"),
        ("0.5.15", {"TASK-1.md": "- A.\n\n## 1.0.0\n"}, "heading"),
    ],
)
def test_release_refuses(
    tmp_path: Path, version: str, fragments: dict[str, str], match: str
) -> None:
    root = _repo(tmp_path, fragments)
    with pytest.raises(release.ReleaseError, match=match):
        release.release(root, version)
    assert (root / "CHANGELOG.md").read_text() == _CHANGELOG
    assert (root / "VERSION").read_text() == _CURRENT


def test_check_fails_on_unreleased_section(tmp_path: Path) -> None:
    """An edit of the CHANGELOG without a fragment fails the check."""
    root = _repo(tmp_path, {})
    path = root / "CHANGELOG.md"
    path.write_text(
        _CHANGELOG.replace("# Changelog\n", "# Changelog\n\n## Unreleased\n\n- New.\n")
    )
    problems = release.check(root)
    assert any("Unreleased" in p for p in problems)


def test_check_fails_when_the_version_is_not_the_top_section(tmp_path: Path) -> None:
    root = _repo(tmp_path, {})
    (root / "VERSION").write_text("0.5.15\n")
    assert any("top section" in p for p in release.check(root))


@pytest.mark.parametrize("text", ["", "0.5\n", "0.5.14\n0.5.15\n", "v0.5.14\n"])
def test_check_fails_on_a_bad_version_file(tmp_path: Path, text: str) -> None:
    root = _repo(tmp_path, {})
    (root / "VERSION").write_text(text)
    assert any("one version" in p for p in release.check(root))
