"""Real code sandboxes for tests (task-36, task-38).

The root file system is a small folder with the host ``/usr`` bound
read-only, so the tests need no image. ``probe_or_skip`` skips a test with
the probe reason when bwrap cannot make namespaces on the host.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.sandbox import launcher
from hagent_app.sandbox.launcher import Runtime
from hagent_app.sandbox.service import EffectiveLimits, Sandbox, effective_limits


def host_rootfs(base: Path) -> Path:
    """A root file system folder for bwrap, with mount points for the host /usr.

    It has the links of a merged-/usr system (``/bin`` to ``usr/bin``).
    """
    root = base / "rootfs"
    for name in ("usr", "tmp", "dev", "workspace", "etc"):
        (root / name).mkdir(parents=True, exist_ok=True)
    for name in ("bin", "sbin", "lib", "lib64"):
        link = root / name
        if Path(f"/usr/{name}").is_dir() and not link.is_symlink():
            link.symlink_to(f"usr/{name}")
    open_to_others(root)
    return root


def open_to_others(path: Path) -> None:
    """As root, let the workspace UID reach ``path``.

    pytest makes its temporary folders with mode 0700. In the app, the
    sandbox service opens the data folder itself (``allow_search``).
    """
    if os.geteuid() != 0:
        return
    for folder in [path, *path.parents]:
        info = folder.stat()
        if folder == Path("/") or info.st_uid != 0:
            break
        folder.chmod(stat.S_IMODE(info.st_mode) | 0o055)


def host_runtime(base: Path, *, seccomp_on: bool = True) -> Runtime:
    """A runtime that uses the host /usr as the sandbox programs."""
    return Runtime(
        rootfs=host_rootfs(base),
        host_binds=(("/usr", "/usr"),),
        chain_path=os.environ.get("PATH", launcher.CHAIN_PATH),
        seccomp=seccomp_on,
        # The app image has keyutils; a test host may not.
        new_keyring=shutil.which("keyctl") is not None,
    )


async def probe_or_skip(base: Path) -> Sandbox:
    """A probed sandbox service on the host runtime, or skip the test."""
    open_to_others(base)
    sandbox = Sandbox(None, base / "data", host_runtime(base), allow_same_uid=True)
    status = await sandbox.probe()
    if not status.available:
        pytest.skip(f"bwrap cannot run on this host: {status.reason}")
    return sandbox


class SandboxSource:
    """The ``SandboxSource`` of the tool env, with a real sandbox service."""

    def __init__(
        self, sandbox: Sandbox, settings: Mapping[str, Any] | None = None
    ) -> None:
        self.sandbox = sandbox
        self.settings = dict(settings or {})

    def service(self) -> Sandbox:
        return self.sandbox

    def limits_for(self, definition: AgentDefinition) -> EffectiveLimits:
        return effective_limits(definition, self.settings)
