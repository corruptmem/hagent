"""The CHANGELOG fragments and the release step (TASK-96, scripts/release.py)."""

import importlib.util
import shutil
from pathlib import Path
from types import ModuleType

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
