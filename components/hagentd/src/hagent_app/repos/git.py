"""The hardened git runner of the repository push (design-machine 21).

Only the app runs git here, on a bare repository that the app owns: the
mirror of a repository of a machine (``machine/mirror.py``). The content of
the mirror comes from the machine. So each command:

- names the git directory and the working tree explicitly (``--git-dir``
  and ``--work-tree``). The working tree is an empty app folder.
- starts with an environment that holds no inherited variable. No system
  configuration, no user configuration and no system attributes file
  apply. ``HOME`` and ``XDG_CONFIG_HOME`` point to an empty app folder.
- sets the hardened options of ``hardened_options`` on the command line.
  Command-line options win over the configuration of the git directory.
- reads attributes from the empty tree (``--attr-source``), so a
  ``.gitattributes`` file of the repository has no effect.
- has a time limit.

Terms:

- **Subcommand**: the first argument after the global options, for example
  ``push``. The runner refuses each subcommand that is not in
  ``ALLOWED_COMMANDS``. None of them writes in the git directory.
- **Fast path**: a read of the git directory with no git process
  (``repos/objects.py``, TASK-236). ``Git.head`` reads the commit of
  ``main`` this way.
- **Remote steps** (TASK-66.11): ``Git.push`` and ``Git.ls_remote``. They
  name the remote by URL, so no remote and no tracking ref goes into the
  configuration of the git directory. They allow only the protocols that
  the caller names (``REMOTE_PROTOCOLS``: https and ssh). The caller gives
  the credential as environment variables and files outside the repository
  (``repos/remote.py``), never on the command line.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
from collections.abc import Mapping, Sequence
from pathlib import Path

from hagent_app.backup.gate import Guard
from hagent_app.repos.objects import loose_commit, unborn

_LOG = logging.getLogger(__name__)

BRANCH = "main"
BRANCH_REF = f"refs/heads/{BRANCH}"
# The object ID of the empty tree. Git knows it in each repository.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
GIT_SECONDS = 30.0
# The most bytes of git output that the runner keeps for an error text.
_ERROR_MAX = 2000
# The subcommands that the app uses. Each other subcommand fails.
ALLOWED_COMMANDS = frozenset({"rev-parse", "push", "ls-remote"})
# The protocols of ``push`` and ``ls-remote``. Each other protocol (file,
# ext, git, http) is refused (``protocol.allow=never``). A test names
# ``file`` to push to a local bare repository.
REMOTE_PROTOCOLS = ("https", "ssh")
# The time limit of one push and of one ls-remote.
PUSH_SECONDS = 120.0
# The error code of a push that the remote refused as no fast-forward, and
# the reasons of ``git push --porcelain`` that give it.
PUSH_REJECTED = "push_rejected"
_NOT_FAST_FORWARD = (b"(non-fast-forward)", b"(fetch first)", b"(stale info)")
# The remote answered and refused the push, for example for a protected branch.
PUSH_REFUSED = "push_refused"
_REFUSED = b"[remote rejected]"
LS_REMOTE_SECONDS = 30.0


def _protocol_config(protocols: Sequence[str]) -> tuple[str, ...]:
    """The ``-c`` options that allow ``protocols`` only."""
    return (
        "protocol.allow=never",
        *(f"protocol.{name}.allow=always" for name in protocols),
    )


def hardened_options(home: Path) -> tuple[str, ...]:
    """The ``-c`` options of each command. ``home`` is the empty work tree."""
    return (
        f"core.hooksPath={os.devnull}",
        "core.fsmonitor=false",
        "core.untrackedCache=false",
        "core.symlinks=true",
        "core.autocrlf=false",
        "core.quotePath=false",
        "protocol.file.allow=never",
        "protocol.ext.allow=never",
        "submodule.recurse=false",
        "commit.gpgSign=false",
        "tag.gpgSign=false",
        "credential.helper=",
        # Git opens .mailmap without O_NONBLOCK for log and show, so a FIFO
        # with that name stalls them until the time limit.
        "log.mailmap=false",
        f"mailmap.file={os.devnull}",
        "mailmap.blob=",
        "gc.auto=0",
        "maintenance.auto=false",
        "init.defaultBranch=" + BRANCH,
        f"safe.directory={home}",
    )


# The stderr texts of ``git ls-remote`` (lower case) for an HTTP 401 answer
# to a read with no credential. GitHub answers 401 for a private repository
# and for a missing one. git then asks for a user name, which the prompt
# settings refuse. Only these texts make a remote private. A 403, a 404 and
# each other failure give no result (fail closed): a rate limit or a proxy
# can answer 403 or 404 for a public repository (TASK-66.11.1 review L5).
_REFUSED_READ = (
    "could not read username",
    "terminal prompts disabled",
    "returned error: 401",
)


class GitError(RuntimeError):
    """A git command failed. ``code`` is a stable identifier."""

    def __init__(self, message: str, code: str = "git_failed") -> None:
        super().__init__(message)
        self.code = code


def _kill(process: asyncio.subprocess.Process, *, group: bool = False) -> None:
    """Kill ``process``. With ``group``, kill its whole process group: the
    process started a session of its own (``git push`` starts children)."""
    with contextlib.suppress(ProcessLookupError):
        if group:
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()


# The most seconds that the app waits for a killed git (``_reap``).
REAP_SECONDS = 30.0


async def _reap(
    process: asyncio.subprocess.Process, seconds: float | None = None
) -> None:
    """Wait until the killed ``process`` ends, at most ``seconds``. A
    SIGKILL ends git at once, so the wait is short. A git in an
    uninterruptible sleep (a stuck file system) can outlive the kill: the
    wait then ends with an error log, so a stop of the app does not hang.

    A cancellation during the wait does not stop it. It is kept, and
    ``_reap`` raises ``CancelledError`` after the wait. So the caller never
    loses a cancellation (the stop of the app), and git ends before the
    caller releases the repository lock."""
    limit = REAP_SECONDS if seconds is None else seconds
    waiter = asyncio.ensure_future(process.wait())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    cancelled = False
    while not waiter.done():
        left = deadline - loop.time()
        if left <= 0:
            waiter.cancel()
            _LOG.error(
                "git (process %d) did not end %.1f seconds after the kill",
                process.pid,
                limit,
            )
            break
        try:
            await asyncio.wait_for(asyncio.shield(waiter), left)
        except asyncio.CancelledError:
            cancelled = True
        except TimeoutError:
            continue
    if cancelled:
        raise asyncio.CancelledError


class Git:
    """Runs hardened git commands on one bare repository.

    ``git_dir`` is the git directory (app-owned). ``home`` is an empty app
    folder: the home and the work tree of each command. ``ref`` is the one
    branch of the repository (``main``).
    """

    def __init__(
        self,
        git_dir: Path,
        home: Path,
        *,
        timeout: float = GIT_SECONDS,
        git: str = "git",
        ref: str = BRANCH_REF,
    ) -> None:
        self.git_dir = git_dir
        self.home = home
        self.ref = ref
        self._timeout = timeout
        self._git = git

    def available(self) -> bool:
        """True if the git command exists."""
        return shutil.which(self._git) is not None

    def environment(self) -> dict[str, str]:
        """The environment of each command. It inherits only ``PATH``."""
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home),
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "/bin/false",
            "SSH_ASKPASS": "/bin/false",
            "GIT_EDITOR": "/bin/false",
            "GIT_PAGER": "cat",
            "PAGER": "cat",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_PROTOCOL_FROM_USER": "0",
        }

    def argv(self, *args: str, config: Sequence[str] = ()) -> list[str]:
        """The full command line of ``git <args>``, with no check.

        ``_exec`` checks the subcommand. Tests use this to prove the options.
        """
        command = [
            self._git,
            "--no-pager",
            "--no-replace-objects",
            f"--git-dir={self.git_dir}",
            f"--work-tree={self.home}",
            # Read attributes from the empty tree, not from the repository.
            f"--attr-source={EMPTY_TREE}",
        ]
        # The work tree option would turn the reflog of a bare repository
        # on.
        for option in (
            *hardened_options(self.home),
            "core.logAllRefUpdates=false",
            *config,
        ):
            command += ["-c", option]
        return [*command, *args]

    async def _exec(
        self,
        args: tuple[str, ...],
        *,
        seconds: float | None = None,
        config: Sequence[str] = (),
        env: Mapping[str, str] | None = None,
        guard: Guard | None = None,
    ) -> tuple[int, bytes, bytes]:
        """Run one command in a session of its own. A stop kills its whole
        process group. ``seconds`` replaces the time limit of the runner.
        ``config`` adds ``-c`` options after the hardened options. ``env``
        adds variables to the environment (the credential of a remote
        step). git starts inside ``guard``, and runs outside of it."""
        if not args or args[0] not in ALLOWED_COMMANDS:
            msg = f"git {args[0] if args else ''} is not allowed"
            raise GitError(msg, "git_refused")
        if not self.available():
            msg = "the git command is not installed"
            raise GitError(msg, "git_missing")
        async with contextlib.nullcontext() if guard is None else guard():
            process = await asyncio.create_subprocess_exec(
                *self.argv(*args, config=config),
                env=self.environment() | dict(env or {}),
                cwd=self.home,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        limit = self._timeout if seconds is None else seconds
        try:
            async with asyncio.timeout(limit):
                out, err = await process.communicate()
        except TimeoutError as exc:
            _kill(process, group=True)
            await _reap(process)
            msg = f"git {args[0]} took longer than {limit:.0f} seconds"
            raise GitError(msg, "git_timeout") from exc
        except BaseException:
            # A cancellation: git must end before the caller releases the
            # repository lock.
            _kill(process, group=True)
            await _reap(process)
            raise
        return process.returncode or 0, out, err

    @staticmethod
    def _checked(args: tuple[str, ...], code: int, out: bytes, err: bytes) -> bytes:
        if code != 0:
            text = err.decode("utf-8", errors="replace").strip()[:_ERROR_MAX]
            msg = f"git {args[0]} failed: {text or f'exit code {code}'}"
            raise GitError(msg)
        return out

    async def head(self) -> str | None:
        """The commit SHA of ``main``, or ``None`` before the first commit."""
        loose = await self._loose()
        if loose is not None:
            return loose[0]
        if self.available() and await asyncio.to_thread(unborn, self.git_dir, self.ref):
            return None
        code, out, _ = await self._exec(
            ("rev-parse", "--verify", "--quiet", self.ref + "^{commit}")
        )
        if code != 0:
            return None
        return out.decode().strip() or None

    async def _loose(self) -> tuple[str, str] | None:
        """The last commit of ``main`` and its tree, read with no git
        process (``objects.loose_commit``). ``None``: ask git."""
        if not self.available():
            return None
        return await asyncio.to_thread(loose_commit, self.git_dir, self.ref)

    async def push(  # noqa: PLR0913 - one push
        self,
        url: str,
        *refspecs: str,
        lease: str | None = None,
        env: Mapping[str, str] | None = None,
        config: Sequence[str] = (),
        protocols: Sequence[str] = REMOTE_PROTOCOLS,
        seconds: float = PUSH_SECONDS,
        guard: Guard | None = None,
    ) -> None:
        """Push ``refspecs`` to the remote at ``url`` (TASK-66.11). With none, push
        the branch of the runner to the same branch.

        No force: a remote that has other commits refuses the push. Only ``lease``
        (``<ref>:<commit>``) lets git replace or delete this one ref, and only while
        the remote still has this commit. ``env`` and ``config`` carry
        the credential (``repos/remote.py``). Raise ``GitError``; the caller
        removes each secret from its text. A refusal because the remote
        branch is no ancestor has the code ``PUSH_REJECTED``. git starts inside
        ``guard``.
        """
        args = (
            "push",
            "--quiet",
            "--porcelain",
            *(() if lease is None else (f"--force-with-lease={lease}",)),
            "--",
            url,
            *(refspecs or (f"{self.ref}:{self.ref}",)),
        )
        code, out, err = await self._exec(
            args,
            seconds=seconds,
            config=(*_protocol_config(protocols), *config),
            env=env,
            guard=guard,
        )
        if code != 0 and any(reason in out for reason in _NOT_FAST_FORWARD):
            text = out.decode("utf-8", errors="replace").strip()[:_ERROR_MAX]
            msg = f"git push was refused: {text}"
            raise GitError(msg, PUSH_REJECTED)
        if code != 0 and _REFUSED in out:
            text = (out + err).decode("utf-8", errors="replace").strip()[:_ERROR_MAX]
            msg = f"the remote refused the push: {text}"
            raise GitError(msg, PUSH_REFUSED)
        self._checked(args, code, out, err)

    async def ls_remote(
        self,
        url: str,
        *,
        env: Mapping[str, str] | None = None,
        config: Sequence[str] = (),
        protocols: Sequence[str] = REMOTE_PROTOCOLS,
        seconds: float = LS_REMOTE_SECONDS,
    ) -> bool:
        """True when ``git ls-remote`` of ``url`` works with the credential
        of ``env`` and ``config`` (none for the public check). ``False``
        only for an HTTP 401 answer (the remote asks for a credential;
        GitHub answers 401 for a private and for a missing repository).
        Each other failure (a 403, a 404, a network failure, a server
        error, a time limit) raises ``GitError``: the check has no result,
        and the caller must not take the remote as private (TASK-66.11.1,
        fail closed)."""
        args = ("ls-remote", "--quiet", "--heads", "--", url)
        code, _out, err = await self._exec(
            args,
            seconds=seconds,
            config=(*_protocol_config(protocols), *config),
            env=env,
        )
        if code == 0:
            return True
        text = err.decode("utf-8", errors="replace").strip()
        if any(marker in text.lower() for marker in _REFUSED_READ):
            return False
        msg = f"git ls-remote has no result: {text[:300]}"
        raise GitError(msg, "ls_remote_failed")
