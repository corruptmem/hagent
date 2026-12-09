"""TASK-208.2: no harness package imports another harness package.

A harness package is the package of one built-in harness: its name is the
kind of the harness (``hagent_app/pipeline``, ``hagent_app/code``). Each
harness may import the surface and ``hagent_app.common``, but not another
harness. The check reads every import: top-level imports, imports inside a
function and imports under ``TYPE_CHECKING``.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path

import hagent_app
from hagent_app.harness.kinds import CODE, MACHINE, PIPELINE

ROOT = Path(hagent_app.__file__).parent
PACKAGE = "hagent_app"
HARNESS_PACKAGES = tuple(d.kind for d in (PIPELINE, CODE, MACHINE))


def _imported(tree: ast.AST, module: str) -> Iterable[tuple[int, str]]:
    """Each module that ``tree`` imports, with its line. ``module`` is the
    dotted name of the file, for relative imports."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = module.split(".")[: -node.level]
                base = ".".join([*parent, base] if base else parent)
            yield node.lineno, base
            # ``from hagent_app import code`` imports the package ``code``.
            for alias in node.names:
                yield node.lineno, f"{base}.{alias.name}"


def cross_imports(root: Path, package: str, harnesses: Iterable[str]) -> list[str]:
    """The imports of one harness package from another, as
    ``path:line -> module``."""
    names = tuple(harnesses)
    found: list[str] = []
    for own in names:
        others = [f"{package}.{n}" for n in names if n != own]
        for path in sorted((root / own).rglob("*.py")):
            rel = path.relative_to(root)
            parts = [package, *rel.with_suffix("").parts]
            if parts[-1] == "__init__":
                parts.append("_")
            module = ".".join(parts)
            for line, name in _imported(ast.parse(path.read_text()), module):
                if any(name == o or name.startswith(o + ".") for o in others):
                    found.append(f"{rel.as_posix()}:{line} -> {name}")
    return sorted(set(found))


def test_each_harness_has_its_own_package() -> None:
    for kind in HARNESS_PACKAGES:
        assert (ROOT / kind / "__init__.py").is_file(), kind


def test_no_harness_package_imports_another_harness_package() -> None:
    found = cross_imports(ROOT, PACKAGE, HARNESS_PACKAGES)
    assert found == [], "a harness imports another harness: " + ", ".join(found)


def test_the_check_finds_a_cross_import(tmp_path: Path) -> None:
    """The check fails on each form of import of another harness."""
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").write_text("")
    (tmp_path / "one" / "a.py").write_text(
        "from typing import TYPE_CHECKING\n"
        "import pkg.common\n"
        "if TYPE_CHECKING:\n"
        "    from pkg.two.x import Y\n"
        "def f():\n"
        "    import pkg.two\n"
        "    from pkg import two\n"
        "    from ..two import z\n"
    )
    found = cross_imports(tmp_path, "pkg", ("one", "two"))
    assert found == [
        "one/a.py:4 -> pkg.two.x",
        "one/a.py:4 -> pkg.two.x.Y",
        "one/a.py:6 -> pkg.two",
        "one/a.py:7 -> pkg.two",
        "one/a.py:8 -> pkg.two",
        "one/a.py:8 -> pkg.two.z",
    ]
    assert cross_imports(tmp_path, "pkg", ("one",)) == []
