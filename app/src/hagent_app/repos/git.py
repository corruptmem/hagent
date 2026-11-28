"""The hardened git runner of the agent repositories (design-code-first 5.3).

Only the app runs git. It runs git outside the sandbox on a working tree
that the code of the agent controls. So each command:

- names the git directory and the working tree explicitly
  (``--git-dir`` and ``--work-tree``). A ``.git`` entry in the tree has no
  effect.
- starts with an environment that holds no inherited variable. No system
  configuration, no user configuration and no system attributes file
  apply. ``HOME`` and ``XDG_CONFIG_HOME`` point to an empty app folder.
- sets the hardened options of ``HARDENED_OPTIONS`` on the command line.
  Command-line options win over the configuration of the git directory.
  No configuration defines a filter, diff or merge driver, so a
  ``.gitattributes`` file in the tree cannot start a program.
- has a time limit.

Terms:

- **Subcommand**: the first argument after the global options, for example
  ``commit``.
- **Branch command**: a subcommand that can make, change or switch a branch.
  The repository has one branch, ``main``. The runner refuses each branch
  command (``BRANCH_COMMANDS``), and it refuses each subcommand that is not
  in ``ALLOWED_COMMANDS``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

BRANCH = "main"
BRANCH_REF = f"refs/heads/{BRANCH}"
GIT_SECONDS = 30.0
# The most bytes of git output that the runner keeps for an error text.
_ERROR_MAX = 2000

# The subcommands that the app uses. Each other subcommand fails.
ALLOWED_COMMANDS = frozenset(
    {
        "init",
        "add",
        "commit",
        "status",
        "rev-parse",
        "rev-list",
        "log",
        "ls-files",
        "for-each-ref",
        "cat-file",
        "diff",
    }
)
# The subcommands that make, change or switch a branch. The runner names
# them in its refusal.
BRANCH_COMMANDS = frozenset(
    {
        "branch",
        "checkout",
        "switch",
        "worktree",
        "symbolic-ref",
        "update-ref",
        "reset",
        "stash",
        "rebase",
        "merge",
        "pull",
        "fetch",
        "cherry-pick",
        "revert",
    }
)


def hardened_options(tree: Path) -> tuple[str, ...]:
    """The ``-c`` options of each command on ``tree``."""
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
        "gc.auto=0",
        "maintenance.auto=false",
        "init.defaultBranch=" + BRANCH,
        # Git refuses a repository whose owner is another user. The tree
        # belongs to the outer UID of the agent, so name this one tree.
        f"safe.directory={tree}",
    )


@dataclass(frozen=True, slots=True)
class Identity:
    """The author and committer of a commit."""

    name: str
    email: str


# The author of the first commit, and of each change of the app.
APP = Identity("app", "app@hagent.invalid")
# The author of each commit of a protected file (design-code-first 7.2).
OPERATOR = Identity("operator", "operator@hagent.invalid")


class GitError(RuntimeError):
    """A git command failed. ``code`` is a stable identifier."""

    def __init__(self, message: str, code: str = "git_failed") -> None:
        super().__init__(message)
        self.code = code


class BranchRefusedError(GitError):
    """A command would make, change or switch a branch."""

    def __init__(self, message: str) -> None:
        super().__init__(message, "branch_refused")


def _kill(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        process.kill()


class Git:
    """Runs hardened git commands on one agent repository.

    ``git_dir`` is the git directory (app-owned, never in the sandbox).
    ``tree`` is the working tree. ``home`` is an empty app folder.
    """

    def __init__(
        self,
        git_dir: Path,
        tree: Path,
        home: Path,
        *,
        timeout: float = GIT_SECONDS,
        git: str = "git",
    ) -> None:
        self.git_dir = git_dir
        self.tree = tree
        self.home = home
        self._timeout = timeout
        self._git = git

    def available(self) -> bool:
        """True if the git command exists."""
        return shutil.which(self._git) is not None

    def environment(self, author: Identity | None = None) -> dict[str, str]:
        """The environment of each command. It inherits only ``PATH``."""
        env = {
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
        if author is not None:
            env |= {
                "GIT_AUTHOR_NAME": author.name,
                "GIT_AUTHOR_EMAIL": author.email,
                "GIT_COMMITTER_NAME": author.name,
                "GIT_COMMITTER_EMAIL": author.email,
            }
        return env

    def argv(self, *args: str) -> list[str]:
        """The full command line of ``git <args>``, with no check.

        ``run`` checks the subcommand. Tests use this to prove the options.
        """
        command = [
            self._git,
            "--no-pager",
            "--no-replace-objects",
            f"--git-dir={self.git_dir}",
            f"--work-tree={self.tree}",
        ]
        for option in hardened_options(self.tree):
            command += ["-c", option]
        return [*command, *args]

    @staticmethod
    def check_command(args: tuple[str, ...]) -> None:
        """Raise ``GitError`` unless the subcommand is allowed."""
        if not args:
            msg = "no git subcommand"
            raise GitError(msg, "git_refused")
        sub = args[0]
        if sub in BRANCH_COMMANDS:
            msg = f"git {sub} is refused: the repository has only the branch {BRANCH!r}"
            raise BranchRefusedError(msg)
        if sub not in ALLOWED_COMMANDS:
            msg = f"git {sub} is not allowed"
            raise GitError(msg, "git_refused")
        if sub == "commit" and any(
            a in {"--amend", "-C", "-c", "--reuse-message", "--reedit-message"}
            for a in args[1:]
        ):
            msg = "git commit may only add a new commit on top of main"
            raise GitError(msg, "git_refused")

    async def _exec(
        self, args: tuple[str, ...], author: Identity | None
    ) -> tuple[int, bytes, bytes]:
        self.check_command(args)
        if not self.available():
            msg = "the git command is not installed"
            raise GitError(msg, "git_missing")
        process = await asyncio.create_subprocess_exec(
            *self.argv(*args),
            env=self.environment(author),
            cwd=self.home,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(self._timeout):
                out, err = await process.communicate()
        except TimeoutError as exc:
            _kill(process)
            await process.wait()
            msg = f"git {args[0]} took longer than {self._timeout:.0f} seconds"
            raise GitError(msg, "git_timeout") from exc
        except BaseException:
            _kill(process)
            raise
        return process.returncode or 0, out, err

    async def run(self, *args: str, author: Identity | None = None) -> bytes:
        """Run ``git <args>`` and return its output. Raise ``GitError``."""
        code, out, err = await self._exec(args, author)
        if code != 0:
            text = err.decode("utf-8", errors="replace").strip()[:_ERROR_MAX]
            msg = f"git {args[0]} failed: {text or f'exit code {code}'}"
            raise GitError(msg)
        return out

    async def text(self, *args: str) -> str:
        """Run ``git <args>`` and return its output as text."""
        return (await self.run(*args)).decode("utf-8", errors="replace")

    # ------------------------------------------------------------ steps

    async def init(self) -> None:
        """Make the git directory with the one branch ``main``, and no hooks."""
        await self.run("init", "--quiet", "--template=", f"--initial-branch={BRANCH}")

    async def head(self) -> str | None:
        """The commit SHA of ``main``, or ``None`` before the first commit."""
        code, out, _ = await self._exec(
            ("rev-parse", "--verify", "--quiet", BRANCH_REF + "^{commit}"), None
        )
        if code != 0:
            return None
        return out.decode().strip() or None

    async def branches(self) -> list[str]:
        """The full names of each branch, for example ``refs/heads/main``."""
        out = await self.text("for-each-ref", "--format=%(refname)", "refs/heads/")
        return [line for line in out.splitlines() if line]

    async def require_main(self) -> None:
        """Raise ``BranchRefusedError`` unless ``main`` is the only branch and
        ``HEAD`` names it."""
        # The git directory belongs to the app: read HEAD from it. It works
        # also before the first commit.
        try:
            head = (self.git_dir / "HEAD").read_text(encoding="utf-8").strip()
        except OSError as err:
            msg = f"cannot read HEAD: {err.strerror}"
            raise GitError(msg) from err
        if head != f"ref: {BRANCH_REF}":
            msg = f"HEAD is {head!r}, not {BRANCH_REF!r}"
            raise BranchRefusedError(msg)
        others = [b for b in await self.branches() if b != BRANCH_REF]
        if others:
            msg = f"the repository has other branches: {', '.join(others)}"
            raise BranchRefusedError(msg)

    async def blob(self, path: str) -> bytes | None:
        """The content of ``path`` in the last commit of ``main``, or ``None``.

        ``cat-file`` reads the stored blob. It runs no filter.
        """
        code, out, _ = await self._exec(
            ("cat-file", "blob", f"{BRANCH_REF}:{path}"), None
        )
        return out if code == 0 else None

    async def commit(
        self, author: Identity, message: str, paths: tuple[str, ...] | None = None
    ) -> str:
        """Commit on ``main`` and return the new commit SHA.

        With ``paths``, the commit holds only those paths. Other changes of
        the tree and of the index stay out of it. With ``None``, it holds
        each change of the tree (``add --all``).
        """
        await self.require_main()
        if paths is None:
            await self.run("add", "--all")
            await self.run(
                "commit",
                "--quiet",
                "--no-verify",
                "--no-edit",
                "-m",
                message,
                author=author,
            )
        else:
            await self.run("add", "--", *paths)
            await self.run(
                "commit",
                "--quiet",
                "--no-verify",
                "--no-edit",
                "--only",
                "-m",
                message,
                "--",
                *paths,
                author=author,
            )
        head = await self.head()
        if head is None:  # pragma: no cover - a commit makes a head
            msg = "the commit made no head"
            raise GitError(msg)
        return head

    async def dirty(self) -> bool:
        """True if the tree holds changes that no commit holds."""
        out = await self.run("status", "--porcelain=v1", "-z", "--untracked-files=all")
        return bool(out)
