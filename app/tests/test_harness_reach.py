"""TASK-208.5: no harness reaches another harness through surface modules.

``tests/test_harness_imports.py`` checks the direct imports of each
harness package. This test follows the imports further. It starts at each
module of a harness package and follows each import that runs when the
module loads: top-level imports and imports inside a function. It skips
the imports under ``if TYPE_CHECKING:``, because they never run. An import
of ``a.b.c`` also loads the packages ``a`` and ``a.b``, so the walk follows
their ``__init__`` modules too.

The walk goes on only through surface modules. It stops at ``app.py`` and
``__main__.py``: they wire the harnesses together. It reports each edge
from a surface module that the walk reached to a module of another
harness, as ``(own harness, surface module, target module)``.

``RECORDED`` lists the edges that stay for now, each with its reason. A
recorded edge that the walk no longer finds fails the test too, so the list
can only become shorter.
"""

from __future__ import annotations

import ast
from collections import deque
from collections.abc import Iterable
from pathlib import Path

import hagent_app
from hagent_app.harness.kinds import CODE, MACHINE, PIPELINE

ROOT = Path(hagent_app.__file__).parent
PACKAGE = "hagent_app"
HARNESSES = tuple(d.kind for d in (PIPELINE, CODE, MACHINE))
# The modules that wire the harnesses together.
STOPS = ("app", "__main__")

type Edge = tuple[str, str, str]

# The edges that stay, with the reason. Each value is a reason, not a rule.
RECORDED: dict[Edge, str] = {
    (
        "pipeline",
        "hagent_app.harness.kinds",
        "hagent_app.machine.check",
    ): "the availability check of the machine descriptor; the machine "
    "package belongs to TASK-210.4",
    (
        "code",
        "hagent_app.harness.kinds",
        "hagent_app.machine.check",
    ): "the availability check of the machine descriptor; the machine "
    "package belongs to TASK-210.4",
    (
        "pipeline",
        "hagent_app.outputs.component",
        "hagent_app.code.declarations",
    ): "the output overview reads the required outputs of the last valid "
    "declarations of a code agent",
    (
        "machine",
        "hagent_app.outputs.component",
        "hagent_app.code.declarations",
    ): "the same output overview edge: the channel /outputs path uses the "
    "outputs component (TASK-210.4); moving the declarations read out of "
    "the code package is TASK-220",
}


def _modules(root: Path, package: str) -> dict[str, Path]:
    """Each module of the package, by dotted name. A package has the name of
    its folder."""
    found: dict[str, Path] = {}
    for path in root.rglob("*.py"):
        parts = [package, *path.relative_to(root).with_suffix("").parts]
        if parts[-1] == "__init__":
            parts.pop()
        found[".".join(parts)] = path
    return found


def _is_type_checking(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _names(tree: ast.AST, module: str, *, is_package: bool) -> set[str]:
    """The dotted names that ``tree`` imports when it runs."""
    names: set[str] = set()

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and _is_type_checking(node):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = module.split(".")
                if not is_package:
                    parent = parent[:-1]
                parent = parent[: len(parent) - node.level + 1]
                base = ".".join([*parent, base] if base else parent)
            names.add(base)
            # ``from hagent_app import code`` loads the package ``code``.
            names.update(f"{base}.{alias.name}" for alias in node.names)
        for inner in ast.iter_child_nodes(node):
            visit(inner)

    visit(tree)
    return names


def _imports(modules: dict[str, Path], module: str) -> set[str]:
    """The app modules that ``module`` loads, with the parent packages of
    each."""
    path = modules[module]
    tree = ast.parse(path.read_text())
    loaded: set[str] = set()
    for name in _names(tree, module, is_package=path.name == "__init__.py"):
        if name not in modules:
            continue
        parts = name.split(".")
        loaded.update(
            ".".join(parts[:i])
            for i in range(2, len(parts) + 1)
            if ".".join(parts[:i]) in modules
        )
    return loaded


def reach(root: Path, package: str, harnesses: Iterable[str]) -> set[Edge]:
    """The edges from a surface module that a harness reaches to a module
    of another harness."""
    names = tuple(harnesses)
    modules = _modules(root, package)
    stops = {f"{package}.{s}" for s in STOPS}

    def harness_of(module: str) -> str | None:
        parts = module.split(".")
        return parts[1] if len(parts) > 1 and parts[1] in names else None

    edges: set[Edge] = set()
    for own in names:
        starts = [m for m in modules if harness_of(m) == own]
        seen = set(starts)
        queue = deque(starts)
        while queue:
            module = queue.popleft()
            for target in _imports(modules, module):
                kind = harness_of(target)
                if kind is not None and kind != own:
                    if harness_of(module) is None:
                        edges.add((own, module, target))
                    continue
                if kind is not None or target in seen or target in stops:
                    continue
                seen.add(target)
                queue.append(target)
    # An import of ``pkg.two.b`` also loads the package ``pkg.two``: keep
    # only the deeper edge.
    return {
        (own, module, target)
        for own, module, target in edges
        if not any(
            o == own and m == module and t.startswith(target + ".") for o, m, t in edges
        )
    }


def test_no_harness_reaches_another_harness_through_the_surface() -> None:
    found = reach(ROOT, PACKAGE, HARNESSES)
    new = sorted(found - RECORDED.keys())
    assert new == [], "a harness reaches another harness: " + ", ".join(
        " -> ".join(edge) for edge in new
    )


def test_each_recorded_edge_still_exists() -> None:
    """A recorded edge that is gone must leave the list."""
    found = reach(ROOT, PACKAGE, HARNESSES)
    gone = sorted(RECORDED.keys() - found)
    assert gone == [], "remove these recorded edges: " + ", ".join(
        " -> ".join(edge) for edge in gone
    )


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_the_walk_follows_only_imports_that_run(tmp_path: Path) -> None:
    """The walk follows top-level and function-level imports and parent
    packages. It skips ``TYPE_CHECKING`` imports and stops at ``app.py``."""
    _write(
        tmp_path,
        {
            "__init__.py": "",
            "one/__init__.py": "",
            "one/a.py": (
                "from typing import TYPE_CHECKING\n"
                "import pkg.surface.near\n"
                "if TYPE_CHECKING:\n"
                "    import pkg.surface.typed\n"
                "def f():\n"
                "    from pkg.surface import late\n"
                "import pkg.app\n"
                "from pkg.deep.inner import x\n"
            ),
            "two/__init__.py": "",
            "two/b.py": "",
            "two/c.py": "",
            "two/d.py": "",
            "two/e.py": "",
            "two/f.py": "",
            "surface/__init__.py": "",
            "surface/near.py": "from pkg.two import b\n",
            "surface/typed.py": "import pkg.two.c\n",
            "surface/late.py": "import pkg.two.d\n",
            "app.py": "import pkg.two.e\n",
            # ``pkg.deep.inner`` also loads the package ``pkg.deep``.
            "deep/__init__.py": "import pkg.two.f\n",
            "deep/inner.py": "x = 1\n",
        },
    )
    found = reach(tmp_path, "pkg", ("one", "two"))
    assert found == {
        ("one", "pkg.surface.near", "pkg.two.b"),
        ("one", "pkg.surface.late", "pkg.two.d"),
        ("one", "pkg.deep", "pkg.two.f"),
    }
