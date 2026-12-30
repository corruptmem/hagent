"""The list of files in the test of the image. That test needs a built image, so a new
module would fail only there."""

from __future__ import annotations

import runpy
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_the_test_of_the_image_knows_each_module() -> None:
    found = runpy.run_path(str(ROOT / "image" / "tests" / "test_content.py"))
    source = ROOT / "agentd"
    modules = {str(p.relative_to(source)) for p in source.glob("src/**/*.py")}
    assert {name for name in found["AGENT"] if name.endswith(".py")} == modules
