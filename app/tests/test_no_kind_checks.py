"""TASK-208.1: the surface never checks the kind of an agent.

The test parses the app sources and fails on a comparison of a ``kind``
attribute with a string literal outside the harness packages. A surface
component asks a harness feature instead (``DESCRIPTORS.has``).
"""

from __future__ import annotations

import ast
from pathlib import Path

import hagent_app

ROOT = Path(hagent_app.__file__).parent

# Packages that belong to one harness, or define the harnesses.
ALLOWED_DIRS = ("harness", "code", "pipeline", "rules", "backtest", "storage")
# Sites that are not dispatch: they reject a kind change or write the kind
# into stored and API data.
ALLOWED_FILES = {"agents/store.py", "agents/definition.py"}


DEFINITION_NAMES = {"definition", "defn", "new_definition", "old_definition"}


def _is_kind(node: ast.expr) -> bool:
    """True for ``<...>.definition.kind`` or ``definition.kind``: the kind
    of an agent definition. Other objects (sandboxes, settings, skills)
    have their own ``kind``."""
    if not (isinstance(node, ast.Attribute) and node.attr == "kind"):
        return False
    base = node.value
    if isinstance(base, ast.Attribute):
        return base.attr in DEFINITION_NAMES
    return isinstance(base, ast.Name) and base.id in DEFINITION_NAMES


def _has_str(node: ast.expr) -> bool:
    if _is_str(node):
        return True
    if isinstance(node, ast.Tuple | ast.Set | ast.List):
        return any(_is_str(e) for e in node.elts)
    return False


def _is_str(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _kind_checks(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            parts = [node.left, *node.comparators]
            if any(_is_kind(p) for p in parts) and any(
                _is_str(p)
                or (
                    isinstance(p, ast.Tuple | ast.Set | ast.List)
                    and any(_is_str(e) for e in p.elts)
                )
                for p in parts
            ):
                lines.append(node.lineno)
        elif isinstance(node, ast.Match) and _is_kind(node.subject):
            lines.append(node.lineno)
    return lines


def test_the_surface_does_not_check_the_kind_of_an_agent() -> None:
    found: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.split("/", 1)[0] in ALLOWED_DIRS or rel in ALLOWED_FILES:
            continue
        found += [f"{rel}:{n}" for n in _kind_checks(ast.parse(path.read_text()))]
    assert found == [], "ask a harness feature, not the kind: " + ", ".join(found)
