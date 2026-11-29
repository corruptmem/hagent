"""Each package imports alone, in a fresh interpreter.

The test session imports modules in one order. That order can hide an
import cycle: a module that fails when it is the first import works when an
earlier test already loaded its dependencies. This test starts a new Python
process for each module, so that each module is the first import.
"""

from __future__ import annotations

import os
import pkgutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import hagent_app

# Modules that a build step imports alone (the image build runs
# ``python -m hagent_app.code.wheel``).
_ENTRY_MODULES = ("hagent_app.code.wheel", "hagent_app.__main__")


def _top_level_modules() -> list[str]:
    names = [
        f"hagent_app.{info.name}"
        for info in pkgutil.iter_modules(hagent_app.__path__)
        if info.name != "__main__"
    ]
    return ["hagent_app", *sorted(names)]


_MODULES = [*_top_level_modules(), *_ENTRY_MODULES]


def test_module_list_covers_packages() -> None:
    assert "hagent_app.tools" in _MODULES
    assert "hagent_app.approvals" in _MODULES
    assert "hagent_app.code" in _MODULES


def _import_alone(module: str) -> str | None:
    """Import ``module`` in a new interpreter. Return the error, or None."""
    result = subprocess.run(  # noqa: S603 - fixed interpreter and module name
        [sys.executable, "-c", f"import {module}"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode == 0:
        return None
    return f"{module}:\n{result.stderr}"


def test_each_module_imports_alone() -> None:
    # The processes run in parallel: one by one they take about 40 seconds.
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        errors = [e for e in pool.map(_import_alone, _MODULES) if e is not None]
    assert not errors, "\n".join(errors)
