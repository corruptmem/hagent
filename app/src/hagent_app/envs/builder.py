"""The builder of agent environments (design-code-first 8.2).

Terms:

- **Environment folder**: ``<data folder>/envs/<agent ID>/``. It holds one
  folder for each build, and the links ``current`` and ``previous``.
- **Build**: one folder ``b-<digest prefix>-<token>`` with a virtual
  environment that uv made from the approved files.
- **Current build**: the build that the link ``current`` names. The sandbox
  binds it read-only at ``/env``. ``previous`` names the build before it,
  so that a worker that still runs on it keeps its files.
- **uv cache**: ``<data folder>/uv-cache/``. One cache serves all agents.
  uv makes hard links from the cache into each build, so the same file of
  the same package uses disk space once.

The builder runs uv outside the sandbox, as the app user, with network. It
starts uv with an explicit environment and explicit options, so no setting
of the app process (for example ``UV_NO_CACHE`` or ``UV_LINK_MODE`` of the
app image) changes a build. uv runs with ``--no-build``: it installs wheels
only, so no build code of a package runs in the app.

uv must not compile the build (``--compile-bytecode``). To compile, uv
starts the interpreter of the new build. That interpreter runs ``site.py``,
and ``site.py`` runs the ``import`` lines of each ``.pth`` file of each
wheel, as the app. So the builder compiles the build itself, with the base
interpreter of the sandbox root and ``-I -S``. The base interpreter never
puts the site-packages of the build on its path, so it reads no ``.pth``
file of the build. ``compileall`` parses and compiles each file. It runs no
code of a module. No step of the app starts ``<build>/bin/python``.

A build has these steps. Each failed step removes the new build and keeps
the current build in force:

1. Write the approved files to a new project folder of the app.
2. ``uv sync --frozen --no-build`` into the new build folder, with the
   CPython 3.14 of the sandbox root.
3. Check the build: Python 3.14 of the sandbox root, and no pip or uv.
4. Compile the site-packages of the build with
   ``<sandbox python> -I -S -m compileall``. A file that does not compile
   fails the build.
5. Run the import check (``check.py``) in the sandbox.
6. Switch ``current`` to the new build (an atomic rename of a link). A
   cancel cannot stop the switch half-way. When the switch completes, the
   new build stays.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import signal
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from hagent_app.envs.files import LOCK_NAME, PYPROJECT_NAME, EnvFiles, normalize
from hagent_app.sandbox.launcher import ROOTFS, SANDBOX_PYTHON_HOME

ENVS_DIR = "envs"
CACHE_DIR = "uv-cache"
HOME_DIR = ".uv-home"
CURRENT = "current"
PREVIOUS = "previous"
BUILD_PREFIX = "b-"
PROJECT_PREFIX = ".project-"
SITE_PACKAGES = Path("lib/python3.14/site-packages")
PYTHON_VERSION = "3.14"
# The host path of the CPython 3.14 of the sandbox root.
SANDBOX_PYTHON_HOST = ROOTFS / SANDBOX_PYTHON_HOME.lstrip("/") / "bin/python3.14"
# The PATH of uv. uv needs no other program.
UV_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
# Variables of the app process that uv may see: proxies and certificates.
# No UV_ variable passes.
PASS_VARIABLES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)
# The time limit of one uv run. The first build of the base template
# downloads about 274 MB.
UV_TIMEOUT_SECONDS = 1800.0
# The PATH and locale of the compile step.
COMPILE_ENV = {"PATH": UV_PATH, "LANG": "C.UTF-8"}
# The part of the uv output that an error keeps.
OUTPUT_BYTES = 64 * 1024
# Names of programs and packages that the environment must not hold
# (design-code-first 8.2: pip and uv are not on the sandbox path).
_FORBIDDEN_PROGRAM = re.compile(r"(pip[0-9.]*|uv|uvx)")
FORBIDDEN_PACKAGES = frozenset({"pip", "uv"})
# The largest RECORD or top_level.txt file that the builder reads.
_META_LIMIT = 4 * 1024 * 1024
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# The import check: (agent ID, build folder, module names) -> the error
# text, or None when each module imports.
type ImportCheck = Callable[[str, Path, tuple[str, ...]], Awaitable[str | None]]


class BuildError(Exception):
    """A failed build step. ``stage`` names the step."""

    def __init__(self, stage: str, text: str) -> None:
        super().__init__(text)
        self.stage = stage
        self.text = text


@dataclass(frozen=True, slots=True)
class BuildResult:
    """The outcome of one build.

    ``build`` is the name of the new current build, or ``None`` after a
    failure. ``stage`` and ``error`` describe a failure.
    """

    build: str | None
    stage: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        """True when the new build is in force."""
        return self.build is not None


def _mkdir(path: Path, mode: int) -> None:
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        msg = f"{path} is not a folder"
        raise BuildError("folder", msg)
    path.chmod(mode)


def _remove(path: Path) -> None:
    """Remove a build or a project folder. Follow no symlink."""
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path, ignore_errors=True)


def _relink(folder: Path, name: str, target: str) -> None:
    """Make ``folder/name`` a link to ``target`` with one atomic rename."""
    temp = folder / f".{name}-{uuid.uuid4().hex[:8]}"
    temp.symlink_to(target)
    temp.replace(folder / name)


def _complete(build: Path) -> bool:
    """True when ``build`` is a real build folder with its ``pyvenv.cfg``."""
    return (
        build.is_dir() and not build.is_symlink() and (build / "pyvenv.cfg").is_file()
    )


def _link_target(link: Path) -> str | None:
    try:
        target = str(link.readlink())
    except OSError:
        return None
    # A link of the builder names one build of the same folder.
    if "/" in target or not target.startswith(BUILD_PREFIX):
        return None
    return target


def _read_meta(path: Path) -> str:
    with path.open("rb") as handle:
        return handle.read(_META_LIMIT).decode(errors="replace")


def top_level_modules(site: Path, dependencies: tuple[str, ...]) -> tuple[str, ...]:
    """The top-level modules of the direct dependencies in ``site``.

    It reads ``top_level.txt`` of each distribution, or else the first part
    of each path in ``RECORD``. It raises ``BuildError`` when a dependency
    is missing.
    """
    found: dict[str, Path] = {}
    for entry in site.iterdir():
        if entry.name.endswith(".dist-info") and entry.is_dir():
            found[
                normalize(entry.name.removesuffix(".dist-info").rsplit("-", 1)[0])
            ] = entry
    modules: list[str] = []
    for name in dependencies:
        info = found.get(name)
        if info is None:
            msg = f"the environment has no package {name}"
            raise BuildError("check", msg)
        names: list[str] = []
        top = info / "top_level.txt"
        if top.is_file():
            names = [line.strip() for line in _read_meta(top).splitlines()]
        else:
            record = info / "RECORD"
            for line in _read_meta(record).splitlines() if record.is_file() else []:
                path = line.split(",", 1)[0]
                first, _, rest = path.partition("/")
                if rest:
                    names.append(first)
                elif first.endswith((".py", ".so")):
                    names.append(first.split(".", 1)[0])
        modules.extend(
            n
            for n in names
            if _IDENTIFIER.fullmatch(n) and n != "__pycache__" and n not in modules
        )
    return tuple(modules)


def verify(build: Path, python: Path) -> None:
    """Raise ``BuildError`` unless ``build`` uses ``python`` (3.14) and
    holds no pip or uv."""
    config: dict[str, str] = {}
    try:
        text = (build / "pyvenv.cfg").read_text()
    except OSError as err:
        msg = f"the build has no pyvenv.cfg: {err}"
        raise BuildError("verify", msg) from err
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            config[key.strip()] = value.strip()
    version = config.get("version_info", "")
    if not version.startswith(f"{PYTHON_VERSION}."):
        msg = f"the build uses Python {version or '(unknown)'}, not {PYTHON_VERSION}"
        raise BuildError("verify", msg)
    home = config.get("home", "")
    if not home or Path(home).resolve() != python.parent.resolve():
        msg = f"the build uses the Python in {home or '(unknown)'}, not {python}"
        raise BuildError("verify", msg)
    bin_dir = build / "bin"
    programs = (
        sorted(
            p.name for p in bin_dir.iterdir() if _FORBIDDEN_PROGRAM.fullmatch(p.name)
        )
        if bin_dir.is_dir()
        else []
    )
    site = build / SITE_PACKAGES
    packages = (
        sorted(
            {
                normalize(e.name.removesuffix(".dist-info").rsplit("-", 1)[0])
                for e in site.iterdir()
                if e.name.endswith(".dist-info")
            }
            & FORBIDDEN_PACKAGES
        )
        if site.is_dir()
        else []
    )
    if programs or packages:
        found = ", ".join([*packages, *(f"bin/{p}" for p in programs)])
        msg = f"the environment must not hold pip or uv; it holds {found}"
        raise BuildError("verify", msg)


class EnvBuilder:
    """Builds the environment of each agent and keeps the current build."""

    def __init__(  # noqa: PLR0913 - one argument for each part of a build
        self,
        root: Path,
        cache: Path,
        *,
        python: Path = SANDBOX_PYTHON_HOST,
        uv: str | None = None,
        check: ImportCheck | None = None,
        timeout: float = UV_TIMEOUT_SECONDS,
    ) -> None:
        self.root = root
        self.cache = cache
        self.python = python
        self._uv = uv
        self._check = check
        self._timeout = timeout
        # The names of the builds that live workers of an agent use (set by
        # the code runtime, task-66.4). A switch and a cleanup keep them, so
        # two builds in quick succession never remove the build of a running
        # worker (TASK-66.3 review note N7).
        self.in_use: Callable[[str], set[str]] = lambda _agent_id: set()

    def folder(self, agent_id: str) -> Path:
        """The environment folder of ``agent_id``."""
        return self.root / agent_id

    def current(self, agent_id: str) -> Path | None:
        """The current build of ``agent_id``, or ``None``.

        A build counts only as a real folder with its ``pyvenv.cfg``. After a
        restore the backup holds no environment (``backup_exclude``), so the
        link ``current`` or the build can be missing. The app then builds
        the environment again (TASK-178).
        """
        folder = self.folder(agent_id)
        target = _link_target(folder / CURRENT)
        if target is None:
            return None
        build = folder / target
        return build if _complete(build) else None

    def cleanup(self) -> int:
        """Remove half-built folders: each build that ``current`` and
        ``previous`` do not name, and each project folder. Call it at start,
        before any build. Return the count."""
        count = 0
        try:
            folders = [
                p for p in self.root.iterdir() if p.is_dir() and not p.is_symlink()
            ]
        except FileNotFoundError:
            return 0
        for folder in folders:
            if folder.name.startswith("."):
                continue
            keep = {
                t
                for t in (
                    _link_target(folder / CURRENT),
                    _link_target(folder / PREVIOUS),
                )
                if t is not None
            } | self.in_use(folder.name)
            for entry in folder.iterdir():
                if entry.name in {CURRENT, PREVIOUS} or entry.name in keep:
                    continue
                _remove(entry)
                count += 1
        return count

    async def build(self, agent_id: str, files: EnvFiles) -> BuildResult:
        """Build the environment of ``agent_id`` from ``files``.

        On success the new build is current. On a failure the current build
        stays, and the new folder goes away.
        """
        token = uuid.uuid4().hex[:8]
        folder = self.folder(agent_id)
        name = f"{BUILD_PREFIX}{files.digest[:16]}-{token}"
        build = folder / name
        project = folder / f"{PROJECT_PREFIX}{token}"
        switch: asyncio.Future[None] | None = None
        try:
            dependencies = self._dependencies(files)
            await asyncio.to_thread(self._prepare, folder, project, files)
            await self._sync(project, build)
            await asyncio.to_thread(verify, build, self.python)
            await self._compile(build)
            await self._import_check(agent_id, build, dependencies)
            # A cancel does not stop the thread of the switch. So the
            # finally block waits for it and then reads the link.
            switch = asyncio.ensure_future(
                asyncio.to_thread(self._switch, folder, name)
            )
            await asyncio.shield(switch)
            return BuildResult(name)
        except BuildError as err:
            return BuildResult(None, err.stage, err.text)
        finally:
            if switch is not None:
                await asyncio.wait({switch})
            await asyncio.shield(asyncio.to_thread(_remove, project))
            if _link_target(folder / CURRENT) != name:
                await asyncio.shield(asyncio.to_thread(_remove, build))

    async def _import_check(
        self, agent_id: str, build: Path, dependencies: tuple[str, ...]
    ) -> None:
        if self._check is None:
            return
        modules = await asyncio.to_thread(
            top_level_modules, build / SITE_PACKAGES, dependencies
        )
        error = await self._check(agent_id, build, modules)
        if error is not None:
            raise BuildError("check", error)

    @staticmethod
    def _dependencies(files: EnvFiles) -> tuple[str, ...]:
        try:
            return files.dependencies()
        except ValueError as err:
            raise BuildError("files", str(err)) from err

    def _prepare(self, folder: Path, project: Path, files: EnvFiles) -> None:
        if not self.python.is_file():
            msg = f"the sandbox Python {PYTHON_VERSION} is missing at {self.python}"
            raise BuildError("interpreter", msg)
        # The sandbox reads the builds, so these folders are 0755. The
        # cache and the uv home stay private to the app.
        _mkdir(self.root, 0o755)
        _mkdir(folder, 0o755)
        _mkdir(self.cache, 0o700)
        _mkdir(self.root / HOME_DIR, 0o700)
        _mkdir(project, 0o700)
        (project / PYPROJECT_NAME).write_bytes(files.pyproject)
        (project / LOCK_NAME).write_bytes(files.lock)

    def _switch(self, folder: Path, name: str) -> None:
        """Make ``name`` current and the old current build previous. Then
        remove each other build, except a build that a live worker uses.
        One build runs at a time, so no other build of the agent is in
        progress here."""
        old = _link_target(folder / CURRENT)
        if old is not None and not _complete(folder / old):
            # A link to a missing build (for example after a restore) is
            # no previous build: no worker can run on it.
            old = None
        if old is not None:
            _relink(folder, PREVIOUS, old)
        else:
            (folder / PREVIOUS).unlink(missing_ok=True)
        _relink(folder, CURRENT, name)
        keep = {name, old} | self.in_use(folder.name)
        for entry in folder.iterdir():
            if entry.name.startswith(BUILD_PREFIX) and entry.name not in keep:
                _remove(entry)

    def uv_argv(self, uv: str, project: Path) -> list[str]:
        """The uv command of one build."""
        return [
            uv,
            "sync",
            "--frozen",
            "--no-build",
            "--no-install-project",
            "--link-mode",
            "hardlink",
            "--no-config",
            "--no-python-downloads",
            "--python",
            str(self.python),
            "--cache-dir",
            str(self.cache),
            "--project",
            str(project),
            "--no-progress",
            "--color",
            "never",
        ]

    def lock_argv(
        self, uv: str, project: Path, exclude_newer: datetime | None = None
    ) -> list[str]:
        """The uv command of a lock (TASK-66.9.2). It has the flags of a
        build: ``--no-build`` (a resolution never builds an sdist to read
        its metadata), ``--no-config``, ``--no-python-downloads``, the
        sandbox interpreter and the shared cache. A cached wheel of a built
        sdist can then never enter the cache (TASK-66.3 review N5).

        ``exclude_newer`` makes uv use only versions that the index
        published before that time: the minimum age of a package."""
        age = (
            [
                "--exclude-newer",
                exclude_newer.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ]
            if exclude_newer is not None
            else []
        )
        return [
            uv,
            "lock",
            *age,
            "--no-build",
            "--no-config",
            "--no-python-downloads",
            "--python",
            str(self.python),
            "--cache-dir",
            str(self.cache),
            "--project",
            str(project),
            "--no-progress",
            "--color",
            "never",
        ]

    async def lock(
        self, agent_id: str, files: EnvFiles, exclude_newer: datetime | None = None
    ) -> bytes:
        """Run ``uv lock`` on a scratch copy of ``files`` and return the new
        ``uv.lock``. The old lock of ``files`` keeps each pin that the
        change does not touch. Raise ``BuildError`` (stage ``lock``)."""
        uv = self._uv or shutil.which("uv")
        if uv is None:
            raise BuildError("uv", "the program uv is missing")
        token = uuid.uuid4().hex[:8]
        folder = self.folder(agent_id)
        project = folder / f"{PROJECT_PREFIX}lock-{token}"
        try:
            await asyncio.to_thread(self._prepare, folder, project, files)
            code, text = await self._run(
                self.lock_argv(uv, project, exclude_newer),
                # uv lock makes no environment; the scratch path keeps the
                # variable away from each real build.
                self.uv_env(project / ".venv"),
                project,
                label="uv lock",
                stage="lock",
                start_stage="uv",
            )
            if code != 0:
                msg = f"uv lock failed (exit code {code}): {text}"
                raise BuildError("lock", msg)
            try:
                return await asyncio.to_thread((project / LOCK_NAME).read_bytes)
            except OSError as err:
                msg = f"uv lock wrote no lock file: {err}"
                raise BuildError("lock", msg) from err
        finally:
            await asyncio.shield(asyncio.to_thread(_remove, project))

    def uv_env(self, build: Path) -> dict[str, str]:
        """The full environment of uv. Nothing else of the app passes."""
        env = {
            "PATH": UV_PATH,
            "HOME": str(self.root / HOME_DIR),
            "LANG": "C.UTF-8",
            "UV_PROJECT_ENVIRONMENT": str(build),
        }
        for name in PASS_VARIABLES:
            value = os.environ.get(name)
            if value is not None:
                env[name] = value
        return env

    def compile_argv(self, build: Path) -> list[str]:
        """The compile command of one build. It uses the base interpreter,
        never the interpreter of the build."""
        return [
            str(self.python),
            "-I",
            "-S",
            "-m",
            "compileall",
            "-q",
            "-j",
            "0",
            str(build / SITE_PACKAGES),
        ]

    async def _sync(self, project: Path, build: Path) -> None:
        uv = self._uv or shutil.which("uv")
        if uv is None:
            raise BuildError("uv", "the program uv is missing")
        code, text = await self._run(
            self.uv_argv(uv, project),
            self.uv_env(build),
            project,
            label="uv",
            stage="sync",
            start_stage="uv",
        )
        if code != 0:
            msg = f"uv sync failed (exit code {code}): {text}"
            raise BuildError("sync", msg)

    async def _compile(self, build: Path) -> None:
        code, text = await self._run(
            self.compile_argv(build),
            dict(COMPILE_ENV),
            build,
            label="compileall",
            stage="compile",
            start_stage="compile",
        )
        if code != 0:
            msg = f"compileall failed (exit code {code}): {text}"
            raise BuildError("compile", msg)

    async def _run(  # noqa: PLR0913 - the command and its error names
        self,
        argv: list[str],
        env: dict[str, str],
        cwd: Path,
        *,
        label: str,
        stage: str,
        start_stage: str,
    ) -> tuple[int, str]:
        """Run one program of a build in its own session, with the time
        limit. A time-out or a cancel kills the program and its children.
        Return the exit code and the end of the output."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                cwd=cwd,
                start_new_session=True,
                umask=0o022,
            )
        except OSError as err:
            msg = f"cannot start {label}: {err}"
            raise BuildError(start_stage, msg) from err
        output = bytearray()

        async def read() -> None:
            assert proc.stdout is not None  # noqa: S101 - PIPE above
            while chunk := await proc.stdout.read(65536):
                output.extend(chunk)
                del output[:-OUTPUT_BYTES]

        try:
            await asyncio.wait_for(asyncio.gather(read(), proc.wait()), self._timeout)
        except TimeoutError as err:
            _kill(proc)
            await asyncio.shield(proc.wait())
            msg = f"{label} did not finish in {self._timeout:.0f} s"
            raise BuildError(stage, msg) from err
        except BaseException:
            # A cancel (the app stops) kills the program and its children.
            _kill(proc)
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(proc.wait()), 5.0)
            raise
        code = proc.returncode
        assert code is not None  # noqa: S101 - wait() returned
        return code, output.decode(errors="replace").strip()


def _kill(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
