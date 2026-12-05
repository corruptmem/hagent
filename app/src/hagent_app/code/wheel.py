"""The wheel of the client library ``hagent`` (design-code-first 10.3).

The image ships the wheel at ``WHEEL_PATH``, and the base template of the
agent environments pins it with its SHA-256 hash in ``uv.lock``. So the wheel
must have the same bytes on each build of the same sources. A build backend
writes its own version into the wheel, so this module builds the wheel
itself, with the standard library only:

- each file of ``client/src/hagent`` (no ``__pycache__``), in name order;
- the time stamp 1980-01-01 and the mode 0644 for each entry;
- no compression (``ZIP_STORED``), so the zlib version of the host does not
  change the bytes;
- ``METADATA`` from ``client/pyproject.toml``, ``WHEEL`` and ``RECORD``.

Run ``python -m hagent_app.code.wheel OUT_DIR`` to write the wheel. The
image build runs it. A test checks that the hash of the template lock is
the hash of the wheel of the current sources. After a change of the client
library, ``python -m hagent_app.code.wheel --lock`` writes the new hash into
the template lock. Each agent keeps its own lock (``env/uv.lock``). At app
start the app writes the hash of the template lock into the ``hagent`` entry
of each lock and builds the environment again (TASK-93,
``EnvService.update_client``). The other pins do not change.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import sys
import tomllib
import zipfile
from pathlib import Path

CLIENT = Path(__file__).resolve().parents[4] / "client"
TEMPLATE_LOCK = Path(__file__).resolve().parents[1] / "envs" / "template" / "uv.lock"
WHEELS_DIR = "/opt/hagent/wheels"
NAME = "hagent"
_DATE = (1980, 1, 1, 0, 0, 0)
_MODE = 0o100644 << 16
_TAG = "py3-none-any"


def _meta(client: Path) -> tuple[str, str]:
    """The version and the METADATA text of the client library."""
    project = tomllib.loads((client / "pyproject.toml").read_text())["project"]
    lines = [
        "Metadata-Version: 2.4",
        f"Name: {project['name']}",
        f"Version: {project['version']}",
        f"Summary: {project['description']}",
        f"Requires-Python: {project['requires-python']}",
        *[f"Requires-Dist: {dep}" for dep in project.get("dependencies", [])],
    ]
    return str(project["version"]), "\n".join(lines) + "\n"


def wheel_name(client: Path = CLIENT) -> str:
    """The file name of the wheel."""
    version, _ = _meta(client)
    return f"{NAME}-{version}-{_TAG}.whl"


def _digest(data: bytes) -> str:
    raw = hashlib.sha256(data).digest()
    return "sha256=" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def wheel_bytes(client: Path = CLIENT) -> bytes:
    """The bytes of the wheel of the sources in ``client``."""
    version, metadata = _meta(client)
    package = client / "src" / NAME
    info = f"{NAME}-{version}.dist-info"
    files: list[tuple[str, bytes]] = [
        (path.relative_to(package.parent).as_posix(), path.read_bytes())
        for path in sorted(package.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    ]
    wheel = (
        "Wheel-Version: 1.0\nGenerator: hagent_app.code.wheel\n"
        f"Root-Is-Purelib: true\nTag: {_TAG}\n"
    )
    files += [
        (f"{info}/METADATA", metadata.encode()),
        (f"{info}/WHEEL", wheel.encode()),
    ]
    record = "".join(f"{name},{_digest(data)},{len(data)}\n" for name, data in files)
    files.append((f"{info}/RECORD", (record + f"{info}/RECORD,,\n").encode()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        for name, data in files:
            entry = zipfile.ZipInfo(name, date_time=_DATE)
            entry.external_attr = _MODE
            entry.create_system = 3
            archive.writestr(entry, data)
    return out.getvalue()


def wheel_hash(client: Path = CLIENT) -> str:
    """The SHA-256 hash of the wheel, as ``uv.lock`` writes it."""
    return "sha256:" + hashlib.sha256(wheel_bytes(client)).hexdigest()


def write(out_dir: Path, client: Path = CLIENT) -> Path:
    """Write the wheel into ``out_dir``. Return its path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / wheel_name(client)
    path.write_bytes(wheel_bytes(client))
    return path


def update_lock(lock: Path = TEMPLATE_LOCK, client: Path = CLIENT) -> bool:
    """Write the hash of the current wheel into the ``hagent`` entry of
    ``lock``. Return True when the file changed."""
    text = lock.read_text()
    name = re.escape(wheel_name(client))
    pattern = re.compile(
        rf'(\{{ filename = "{name}", hash = ")sha256:[0-9a-f]{{64}}(" \}})'
    )
    new, count = pattern.subn(rf"\g<1>{wheel_hash(client)}\g<2>", text)
    if count != 1:
        msg = f"{lock} has no single wheel entry for {wheel_name(client)}"
        raise ValueError(msg)
    if new == text:
        return False
    lock.write_text(new)
    return True


def main(argv: list[str]) -> int:
    """``python -m hagent_app.code.wheel OUT_DIR [CLIENT_DIR]``, or
    ``--lock`` to update the template lock."""
    if argv == ["--lock"]:
        changed = update_lock()
        sys.stdout.write(f"{'updated' if changed else 'unchanged'}: {TEMPLATE_LOCK}\n")
        return 0
    if not 1 <= len(argv) <= 2:  # noqa: PLR2004 - one or two arguments
        sys.stderr.write("usage: python -m hagent_app.code.wheel OUT_DIR [CLIENT]\n")
        return 2
    client = Path(argv[1]) if len(argv) == 2 else CLIENT  # noqa: PLR2004
    path = write(Path(argv[0]), client)
    sys.stdout.write(f"{path} {wheel_hash(client)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
