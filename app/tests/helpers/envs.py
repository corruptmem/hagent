"""Local packages and locks for the environment tests (task-66.3).

The tests need no package index. ``wheel`` writes a small wheel with
``zipfile``. ``sdist`` writes a source distribution whose build back end
writes a marker file when any build code runs. ``lock`` runs ``uv lock``
offline against a local folder of packages.
"""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from hagent_app.envs import EnvFiles

UV = shutil.which("uv")
# The base interpreter (not the project virtual environment): uv writes
# its folder into pyvenv.cfg.
PYTHON = Path(sys.base_prefix) / "bin" / "python3.14"

needs_uv = pytest.mark.skipif(
    UV is None or not PYTHON.is_file(), reason="needs uv and a CPython 3.14"
)


def wheel(
    folder: Path, name: str, version: str = "1.0", files: dict[str, str] | None = None
) -> Path:
    """Write a pure Python wheel. ``files`` maps a path in the wheel to text."""
    dist = f"{name}-{version}"
    path = folder / f"{dist}-py3-none-any.whl"
    content = dict(files if files is not None else {f"{name}/__init__.py": "X = 1\n"})
    content[f"{dist}.dist-info/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    )
    content[f"{dist}.dist-info/WHEEL"] = (
        "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    )
    record = []
    for item, text in content.items():
        data = text.encode()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
        record.append(f"{item},sha256={digest.decode()},{len(data)}")
    record.append(f"{dist}.dist-info/RECORD,,")
    content[f"{dist}.dist-info/RECORD"] = "\n".join(record) + "\n"
    with zipfile.ZipFile(path, "w") as archive:
        for item, text in content.items():
            info = zipfile.ZipInfo(item, (2026, 1, 1, 0, 0, 0))
            if "/scripts/" in item:
                info.external_attr = 0o755 << 16
            archive.writestr(info, text)
    return path


def sdist(folder: Path, name: str, marker: Path) -> Path:
    """Write an sdist with static metadata. Its in-tree build back end writes
    ``marker`` on import, so any build step leaves the marker."""
    work = folder / f".src-{name}"
    root = work / f"{name}-1.0"
    root.mkdir(parents=True)
    (root / "PKG-INFO").write_text(
        f"Metadata-Version: 2.2\nName: {name}\nVersion: 1.0\n"
    )
    (root / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "backend"\n'
        'backend-path = ["."]\n'
        f'[project]\nname = "{name}"\nversion = "1.0"\n'
    )
    (root / "backend.py").write_text(
        "import pathlib\n"
        f"pathlib.Path({str(marker)!r}).write_text('build code ran')\n"
        "def _no(*args, **kwargs):\n    raise RuntimeError('no build')\n"
        "build_wheel = build_sdist = _no\n"
        "prepare_metadata_for_build_wheel = get_requires_for_build_wheel = _no\n"
    )
    path = folder / f"{name}-1.0.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        archive.add(root, arcname=root.name)
    shutil.rmtree(work)
    return path


def pyproject(*dependencies: str) -> bytes:
    """A pyproject.toml of an agent with these dependencies."""
    deps = ", ".join(f'"{d}"' for d in dependencies)
    return (
        '[project]\nname = "agent"\nversion = "0.0.0"\n'
        f'requires-python = ">=3.14"\ndependencies = [{deps}]\n'
        "[tool.uv]\npackage = false\n"
    ).encode()


def lock(work: Path, packages: Path, *dependencies: str) -> EnvFiles:
    """Lock ``dependencies`` against the local folder ``packages``, offline."""
    assert UV is not None
    project = work / f".lock-{'-'.join(dependencies) or 'none'}"
    project.mkdir(parents=True, exist_ok=True)
    data = pyproject(*dependencies)
    (project / "pyproject.toml").write_bytes(data)
    subprocess.run(  # noqa: S603 - a test with fixed arguments
        [
            UV,
            "lock",
            "--offline",
            "--no-index",
            "--find-links",
            str(packages),
            "--no-config",
            "--python",
            str(PYTHON),
            "--cache-dir",
            str(work / ".lock-cache"),
        ],
        cwd=project,
        check=True,
        capture_output=True,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(work)},
    )
    return EnvFiles(data, (project / "uv.lock").read_bytes())
