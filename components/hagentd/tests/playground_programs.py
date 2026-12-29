"""The programs of the playground (``components/playground``) for the tests."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

FOLDER = Path(__file__).resolve().parents[2] / "playground"
# ``withhold.py`` is here. compose.yaml puts it next to the programs.
SCENES = FOLDER.parent / "default-template/scenes"


def load(name: str) -> ModuleType:
    """A program of the playground. The folder is no package, and its names
    (``app``, ``model``) must not shadow others."""
    spec = importlib.util.spec_from_file_location(
        f"playground_{name}", FOLDER / f"{name}.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    # A program imports others of its folder (``net``, ``door``).
    sys.path[:0] = [str(FOLDER), str(SCENES)]
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.path[:2]
    return module
