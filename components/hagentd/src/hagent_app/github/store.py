"""The stored credentials of the GitHub App.

The file ``GITHUB_FILE`` in the data folder holds the App ID, the slug, the
client ID, the owner, the private key (PEM) and the installation ID. The
client ID names the App in its JWT. Rules:

- Mode 0600. The app makes a new file with that mode (``O_EXCL``), writes
  it and renames it into place. So no other user can read it for a moment.
- Write-only for each person: no route returns the App ID, the key or the
  installation ID. The state route shows only the slug, the owner and
  whether an installation exists.
- The file never enters a sandbox, a machine or an agent repository. The
  export of the data folder leaves it out (``backup/export.py``). An HA
  backup keeps it, so a restore keeps the connection.
- The client secret and the webhook secret of the conversion are not kept:
  the app does not use them.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

GITHUB_FILE = "github-app.json"


@dataclass(frozen=True, slots=True)
class GitHubCredentials:
    """The credentials of the App. ``installation_id`` is ``None`` until
    the operator installs the App."""

    app_id: int = field(repr=False)
    slug: str
    client_id: str = field(repr=False)
    owner: str | None
    pem: str = field(repr=False)
    installation_id: int | None = field(default=None, repr=False)

    def but(self, **changes: Any) -> GitHubCredentials:
        return replace(self, **changes)

    def secret_values(self) -> list[str]:
        """The values that a response or a log must never show: the key,
        and each line of its body (a part of the key can leak alone)."""
        values = [self.pem.strip()]
        values += [
            line.strip()
            for line in self.pem.splitlines()
            if line.strip() and not line.startswith("-----")
        ]
        return values


def _parse(data: object) -> GitHubCredentials | None:
    if not isinstance(data, dict):
        return None
    app_id, slug, pem = data.get("app_id"), data.get("slug"), data.get("pem")
    client_id = data.get("client_id")
    owner, installation = data.get("owner"), data.get("installation_id")
    if (
        not isinstance(app_id, int)
        or not isinstance(slug, str)
        or not isinstance(client_id, str)
        or not isinstance(pem, str)
        or not (owner is None or isinstance(owner, str))
        or not (installation is None or isinstance(installation, int))
    ):
        return None
    return GitHubCredentials(app_id, slug, client_id, owner, pem, installation)


def _sync_folder(folder: Path) -> None:
    """Write the rename to disk (best effort: some file systems refuse an
    fsync of a folder)."""
    try:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        with contextlib.suppress(OSError):
            os.fsync(fd)
    finally:
        os.close(fd)


class CredentialStore:
    """The credentials file in ``data_dir``."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / GITHUB_FILE

    def load(self) -> GitHubCredentials | None:
        """The stored credentials, or ``None`` for no file or a damaged
        file."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return None
        try:
            return _parse(json.loads(text))
        except ValueError:
            return None

    def save(self, creds: GitHubCredentials) -> None:
        """Write ``creds`` in one step, mode 0600."""
        data = {
            "app_id": creds.app_id,
            "slug": creds.slug,
            "client_id": creds.client_id,
            "owner": creds.owner,
            "pem": creds.pem,
            "installation_id": creds.installation_id,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f".{GITHUB_FILE}.{os.getpid()}")
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(data, out, sort_keys=True)
                # On disk before the rename: a power cut must not leave an
                # empty file in place of the key.
                out.flush()
                os.fsync(out.fileno())
            temp.replace(self.path)
            _sync_folder(self.path.parent)
        except BaseException:
            with contextlib.suppress(OSError):
                temp.unlink()
            raise

    def remove(self) -> bool:
        """Remove the file. Return ``True`` when it existed."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True
