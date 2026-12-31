"""The list of files in the test of the image. That test needs a built image, so a new
module would fail only there."""

from __future__ import annotations

import runpy
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_the_test_of_the_image_knows_each_module_and_each_skill() -> None:
    found = runpy.run_path(str(ROOT / "image" / "tests" / "test_content.py"))
    source = ROOT / "agentd"
    files = {
        str(p.relative_to(source))
        for pattern in ("src/**/*.py", "src/**/*.md", "skills/**/*")
        for p in source.glob(pattern)
        if p.is_file() and "__pycache__" not in p.parts
    }
    named = {n for n in found["AGENT"] if n.startswith(("src/", "skills/"))}
    assert named == files
