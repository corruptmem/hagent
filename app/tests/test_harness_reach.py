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
import functools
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
    # The harnesses reach the same surface modules: parse each one time.
    imports = functools.cache(functools.partial(_imports, modules))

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
            for target in imports(module):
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


@functools.cache
def _app_edges() -> frozenset[Edge]:
    """The edges of the app. Two tests read them."""
    return frozenset(reach(ROOT, PACKAGE, HARNESSES))


def test_no_harness_reaches_another_harness_through_the_surface() -> None:
    found = _app_edges()
    new = sorted(found - RECORDED.keys())
    assert new == [], "a harness reaches another harness: " + ", ".join(
        " -> ".join(edge) for edge in new
    )


def test_each_recorded_edge_still_exists() -> None:
    """A recorded edge that is gone must leave the list."""
    found = _app_edges()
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


# TASK-210.10 (#6): the surface parts that deliver to the conversation of
# an agent. They reach the conversation of a harness only through the
# harness interface: hooks that the app binds, and the features of the
# descriptor. No module that they load imports a harness package.
CONVERSATION_PARTS = ("scheduler", "chat", "link")


def surface_reach(
    root: Path, package: str, parts: Iterable[str], harnesses: Iterable[str]
) -> set[tuple[str, str]]:
    """The edges ``(surface module, harness module)`` that the modules of
    the surface packages ``parts`` reach. The walk goes on through surface
    modules only and stops at ``app.py`` and ``__main__.py``."""
    names = tuple(harnesses)
    modules = _modules(root, package)
    stops = {f"{package}.{s}" for s in STOPS}
    prefixes = tuple(f"{package}.{p}" for p in parts)

    def is_harness(module: str) -> bool:
        parts_of = module.split(".")
        return len(parts_of) > 1 and parts_of[1] in names

    starts = [
        m for m in modules if any(m == p or m.startswith(p + ".") for p in prefixes)
    ]
    seen = set(starts)
    queue = deque(starts)
    edges: set[tuple[str, str]] = set()
    while queue:
        module = queue.popleft()
        for target in _imports(modules, module):
            if is_harness(target):
                edges.add((module, target))
                continue
            if target in seen or target in stops:
                continue
            seen.add(target)
            queue.append(target)
    return {
        (m, t)
        for m, t in edges
        if not any(m == m2 and t2.startswith(t + ".") for m2, t2 in edges)
    }


def test_the_conversation_parts_load_no_harness_module() -> None:
    """The recorded edges (``RECORDED``) stay allowed, with their reasons."""
    recorded = {(module, target) for _own, module, target in RECORDED}
    reached = surface_reach(ROOT, PACKAGE, CONVERSATION_PARTS, HARNESSES)
    found = sorted(reached - recorded)
    assert found == [], "a conversation part loads a harness module: " + ", ".join(
        " -> ".join(edge) for edge in found
    )


# TASK-243: more surface parts that no harness loads, so the walk from the
# harnesses does not see them. They reach a harness only through the harness
# interface: the descriptor features, the turn row format of
# ``harness/turns.py``, the inspect views of ``harness/views.py`` and the
# handles that the app binds (for example the backtest reader of the manage
# component).
BOUNDARY_PARTS = ("pins", "inspection", "tools", "knowledge", "manage")


def test_the_boundary_parts_load_no_harness_module() -> None:
    """The recorded edges (``RECORDED``) stay allowed, with their reasons."""
    recorded = {(module, target) for _own, module, target in RECORDED}
    reached = surface_reach(ROOT, PACKAGE, BOUNDARY_PARTS, HARNESSES)
    found = sorted(reached - recorded)
    assert found == [], "a surface part loads a harness module: " + ", ".join(
        " -> ".join(edge) for edge in found
    )


def test_the_surface_walk_reports_a_harness_import(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "__init__.py": "",
            "one/__init__.py": "",
            "one/a.py": "",
            "chat/__init__.py": "",
            "chat/api.py": (
                "from typing import TYPE_CHECKING\n"
                "import pkg.common.x\n"
                "if TYPE_CHECKING:\n"
                "    import pkg.one.a\n"
            ),
            "common/__init__.py": "",
            "common/x.py": "from pkg.one import a\n",
            "app.py": "import pkg.one.a\n",
        },
    )
    assert surface_reach(tmp_path, "pkg", ("chat",), ("one",)) == {
        ("pkg.common.x", "pkg.one.a")
    }
