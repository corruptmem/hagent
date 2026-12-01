"""The two files of an agent environment (design-code-first 8).

Terms:

- **Environment files**: ``env/pyproject.toml`` and ``env/uv.lock`` of an
  agent. The operator owns them. The app database holds the approved copy
  (table ``code_envs``). The files in the working tree are a rendering.
- **Base template**: the environment files that the app ships in
  ``hagent_app/envs/template/``. A new code agent gets a copy of them in
  the database, once. After that, the app reads the template for that
  agent only for the hash of the client wheel (TASK-93). So an app update
  changes no other pin of an environment.
- **Digest**: the SHA-256 of the two files. The app builds an environment
  again only when the digest of the approved files changes.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from importlib import resources

TEMPLATE_PACKAGE = "hagent_app.envs"
TEMPLATE_DIR = "template"
PYPROJECT_NAME = "pyproject.toml"
LOCK_NAME = "uv.lock"

# PEP 508: the name is the first part of a requirement.
_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def normalize(name: str) -> str:
    """The normalized form of a distribution name (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True, slots=True)
class EnvFiles:
    """The approved ``pyproject.toml`` and ``uv.lock`` of one agent."""

    pyproject: bytes
    lock: bytes

    @property
    def digest(self) -> str:
        """The SHA-256 of both files, with a length prefix for each."""
        sha = hashlib.sha256()
        for part in (self.pyproject, self.lock):
            sha.update(len(part).to_bytes(8, "big"))
            sha.update(part)
        return sha.hexdigest()

    def dependencies(self) -> tuple[str, ...]:
        """The normalized names of the direct dependencies.

        It raises ``ValueError`` when ``pyproject.toml`` is not valid TOML
        or has no ``project.dependencies`` list of texts.
        """
        try:
            data = tomllib.loads(self.pyproject.decode())
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
            msg = f"pyproject.toml is not valid TOML: {err}"
            raise ValueError(msg) from err
        project = data.get("project")
        items = project.get("dependencies", []) if isinstance(project, dict) else []
        if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
            msg = "project.dependencies in pyproject.toml is not a list of texts"
            raise ValueError(msg)
        names: list[str] = []
        for item in items:
            match = _NAME.match(item)
            if match is None:
                msg = f"cannot read the package name of {item!r}"
                raise ValueError(msg)
            names.append(normalize(match.group(1)))
        return tuple(dict.fromkeys(names))


# The wheel entry of the client library ``hagent`` in ``uv.lock``
# (TASK-93). The name part of a
# wheel file name has no "-", so the version must follow "hagent-".
_ENTRY = re.compile(
    r'\{ filename = "(hagent-[0-9][^"/-]*-py3-none-any\.whl)", '
    r'hash = "(sha256:[0-9a-f]{64})" \}'
)


def lock_entry(text: str) -> tuple[str, str] | None:
    """The file name and the hash of the single ``hagent`` wheel entry of
    the lock ``text``, or ``None`` when the lock has no single entry."""
    found = _ENTRY.findall(text)
    if len(found) != 1:
        return None
    name, digest = found[0]
    return str(name), str(digest)


def set_lock_hash(text: str, filename: str, digest: str) -> str:
    """The lock ``text`` with ``digest`` in the wheel entry of ``filename``.
    Only that entry changes. Raise ``ValueError`` when the lock has no
    single entry for ``filename``."""
    pattern = re.compile(
        rf'(\{{ filename = "{re.escape(filename)}", hash = ")'
        rf'sha256:[0-9a-f]{{64}}(" \}})'
    )
    new, count = pattern.subn(lambda m: m.group(1) + digest + m.group(2), text)
    if count != 1:
        msg = f"the lock has no single wheel entry for {filename}"
        raise ValueError(msg)
    return new


def template() -> EnvFiles:
    """The base template that the app ships."""
    folder = resources.files(TEMPLATE_PACKAGE).joinpath(TEMPLATE_DIR)
    return EnvFiles(
        folder.joinpath(PYPROJECT_NAME).read_bytes(),
        folder.joinpath(LOCK_NAME).read_bytes(),
    )
