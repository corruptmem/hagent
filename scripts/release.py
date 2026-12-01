#!/usr/bin/env python3
"""Collect the CHANGELOG fragments into a release.

Each change adds one fragment file to ``changes/`` (see ``changes/README.md``).
A fragment holds the CHANGELOG entry of the change: one or more Markdown
bullets. Parallel branches add different files, so their merges do not
conflict on ``hagent/CHANGELOG.md``.

Usage:

    scripts/release.py VERSION   # mise run release VERSION
    scripts/release.py --check

``VERSION`` writes the section ``## VERSION`` from all fragments, sets the
version in ``hagent/config.yaml`` and deletes the fragments. It does not
commit. ``--check`` only checks the files and exits with 1 on a problem.

The script uses only the standard library.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

CHANGES = Path("changes")
CHANGELOG = Path("hagent/CHANGELOG.md")
CONFIG = Path("hagent/config.yaml")
TITLE = "# Changelog\n"

_FRAGMENT = re.compile(r"^TASK-\d+(\.\d+)*(-\d+)?\.md$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_CONFIG_VERSION = re.compile(r'^version: "(?P<version>[^"]+)"$', re.MULTILINE)
_HEADING = re.compile(r"^## (?P<version>.+)$", re.MULTILINE)


class ReleaseError(Exception):
    """The files do not allow a release."""


def fragments(root: Path) -> list[Path]:
    """The fragment files in natural order (TASK-96 before TASK-100)."""
    found = [p for p in (root / CHANGES).glob("*.md") if p.name.lower() != "readme.md"]
    return sorted(found, key=_natural_key)


def _natural_key(path: Path) -> list[int | str]:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", path.stem)]


def check_fragment(path: Path) -> list[str]:
    """The problems of one fragment file."""
    problems: list[str] = []
    if _FRAGMENT.match(path.name) is None:
        problems.append(
            f"{path.name}: name it after the task, for example TASK-96.md "
            "or TASK-96-2.md"
        )
    text = path.read_text(encoding="utf-8").strip()
    if not text.startswith("- "):
        problems.append(f"{path.name}: the entry must start with '- '")
    if re.search(r"^#", text, re.MULTILINE):
        problems.append(f"{path.name}: the entry must not contain a heading")
    return problems


def config_version(root: Path) -> str:
    """The version in ``hagent/config.yaml``."""
    found = _CONFIG_VERSION.findall((root / CONFIG).read_text(encoding="utf-8"))
    if len(found) != 1:
        msg = f"{CONFIG} must have exactly one version line, found {len(found)}"
        raise ReleaseError(msg)
    return str(found[0])


def check(root: Path) -> list[str]:
    """The problems of the CHANGELOG, the config and the fragments."""
    problems: list[str] = []
    changelog = (root / CHANGELOG).read_text(encoding="utf-8")
    headings = _HEADING.findall(changelog)
    if any(h.strip().lower() == "unreleased" for h in headings):
        problems.append(
            f"{CHANGELOG} has an Unreleased section: put the entry in a "
            f"fragment file in {CHANGES}/ instead"
        )
    try:
        version = config_version(root)
    except ReleaseError as err:
        problems.append(str(err))
    else:
        if not headings or headings[0] != version:
            top = headings[0] if headings else None
            problems.append(
                f"the top section of {CHANGELOG} ({top}) is not the version "
                f"in {CONFIG} ({version})"
            )
    for path in fragments(root):
        problems.extend(check_fragment(path))
    return problems


def _parse(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def release(root: Path, version: str) -> list[Path]:
    """Write the release ``version``. Return the deleted fragments."""
    if _VERSION.match(version) is None:
        msg = f"bad version {version!r}: use MAJOR.MINOR.PATCH"
        raise ReleaseError(msg)
    problems = check(root)
    if problems:
        raise ReleaseError("\n".join(problems))
    current = config_version(root)
    if _parse(version) <= _parse(current):
        msg = f"version {version} is not above the current version {current}"
        raise ReleaseError(msg)
    used = fragments(root)
    if not used:
        msg = f"no fragment files in {CHANGES}/: nothing to release"
        raise ReleaseError(msg)

    changelog_path = root / CHANGELOG
    changelog = changelog_path.read_text(encoding="utf-8")
    if not changelog.startswith(TITLE):
        msg = f"{CHANGELOG} must start with {TITLE.strip()!r}"
        raise ReleaseError(msg)
    entries = "\n".join(p.read_text(encoding="utf-8").strip() + "\n" for p in used)
    rest = changelog.removeprefix(TITLE).lstrip("\n")
    changelog_path.write_text(
        f"{TITLE}\n## {version}\n\n{entries}\n{rest}", encoding="utf-8"
    )

    config_path = root / CONFIG
    config = config_path.read_text(encoding="utf-8")
    config_path.write_text(
        _CONFIG_VERSION.sub(f'version: "{version}"', config), encoding="utf-8"
    )
    for path in used:
        path.unlink()
    return used


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("version", nargs="?", help="the new version, X.Y.Z")
    parser.add_argument("--check", action="store_true", help="only check")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="the repository root (default: the root of this script)",
    )
    args = parser.parse_args(argv)
    try:
        if args.check:
            problems = check(args.root)
            for problem in problems:
                print(problem, file=sys.stderr)
            return 1 if problems else 0
        if args.version is None:
            parser.error("give VERSION or --check")
        used = release(args.root, args.version)
    except ReleaseError as err:
        print(err, file=sys.stderr)
        return 1
    print(f"Wrote {CHANGELOG} section {args.version} from {len(used)} fragments.")
    print(f"Set {CONFIG} to {args.version}. Deleted the fragments.")
    print(
        "Review the diff, then commit: "
        f"git add -A {CHANGES} {CHANGELOG} {CONFIG} && "
        f'git commit -m "chore: release {args.version}"'
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
