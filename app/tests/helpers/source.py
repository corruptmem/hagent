"""Reads of the app source for the tests that check its structure."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path


def trees_with(root: Path, word: str) -> Iterator[tuple[Path, ast.Module]]:
    """Each Python file below ``root`` whose text holds ``word``, and its
    syntax tree, in the order of the paths.

    A test that looks for a name in the tree gives that name as ``word``. A
    file without the word cannot hold the name, so it needs no parse. The
    parse of the whole app costs about 2 s (TASK-236)."""
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if word in text:
            yield path, ast.parse(text)
