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
- reads attributes from the empty tree (``--attr-source``). A
  ``.gitattributes`` file in the tree has no effect at all: no encoding,
  no ``ident`` and no line-end change.
- has a time limit.

Terms:

- **Subcommand**: the first argument after the global options, for example
  ``commit``.
- **Branch command**: a subcommand that can make, change or switch a branch.
  The repository has one branch, ``main``. The runner refuses each branch
  command (``BRANCH_COMMANDS``), and it refuses each subcommand that is not
  in ``ALLOWED_COMMANDS``.
- **Internal step**: a subcommand of ``INTERNAL_COMMANDS``. Only
  ``Git.commit_files``, ``Git.repair_index``, ``Git.code_identity`` and
  ``Git.repack`` run these. ``Git.run`` refuses them.
- **Fast path**: a read of the git directory with no git process
  (``repos/objects.py``, TASK-236). ``Git.head`` reads the commit of
  ``main`` this way.
- **Repack**: ``Git.repack`` puts each object of the git directory into one
  new pack (TASK-66.20, design-code-first 5.3). It removes no object:
  ``--keep-unreachable`` keeps also each object that no ref names.
- **Remote steps** (TASK-66.11, design-code-first 21): ``Git.push`` and
  ``Git.ls_remote`` are internal steps too. They name the remote by URL,
  so no remote and no tracking ref goes into the configuration of the git
  directory. They allow only the protocols that the caller names
  (``REMOTE_PROTOCOLS``: https and ssh). The caller gives the credential
  as environment variables and files outside the tree
  (``repos/remote.py``), never on the command line.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import shutil
import signal
import stat
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from hagent_app.backup.gate import GIT_WRITES
from hagent_app.repos.brain import BRAIN_DIR
from hagent_app.repos.objects import blob_pack, loose_commit, only_branch, unborn
from hagent_app.repos.tree import blob_id

_LOG = logging.getLogger(__name__)

BRANCH = "main"
BRANCH_REF = f"refs/heads/{BRANCH}"
# The object ID of the empty tree. Git knows it in each repository.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
GIT_SECONDS = 30.0
# The time limit of one repack (``Git.repack``). A turn and a worker start
# wait for the repository lock while the repack runs.
REPACK_SECONDS = 120.0
# The options of ``git repack``. ``-a -d`` writes one pack with each object
# and deletes the old packs and the packed loose objects. ``-k`` adds each
# object that no ref names, so the repack drops nothing. ``-n`` writes no
# server information. One thread and 64 MiB of delta window keep the load
# small on a small HA host.
REPACK_ARGS = (
    "repack",
    "-a",
    "-d",
    "--keep-unreachable",
    "-q",
    "-n",
    "--no-write-bitmap-index",
    "--threads=1",
    "--window-memory=64m",
)
# The configuration of the repack only. A delta cache of 32 MiB (git uses
# 256 MiB) keeps the memory small on a small HA host.
REPACK_CONFIG = ("pack.deltaCacheSize=32m",)
# The names of the temporary files of a stopped repack in ``objects/pack``.
REPACK_TEMP = ("tmp_pack_*", "tmp_idx_*", "tmp_rev_*", ".tmp-*")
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
        "show",
        "ls-tree",
    }
)
# The options that no command may hold before ``--`` (TASK-66.2 review N6).
# Each one makes git write a file, read a file outside the repository, or
# start a program: ``--output`` writes a file as root, ``--no-index`` diffs
# two host paths, ``-O`` and ``--orderfile`` read a file, ``--ext-diff`` and
# ``--textconv`` start a driver, ``--exec-path`` moves the git programs.
REFUSED_OPTIONS = (
    "--output",
    "--no-index",
    "--orderfile",
    "--ext-diff",
    "--textconv",
    "--exec-path",
    "--upload-pack",
    "--receive-pack",
)
# Short options that read a file (``-O<file>``).
REFUSED_SHORT = ("-O",)
# The subcommands that only read. Each other subcommand (also each internal
# step) can write, and waits while a backup pauses the writes (TASK-135,
# ``hagent_app.backup.gate``).
READ_COMMANDS = frozenset(
    {
        "check-ignore",
        "rev-parse",
        "rev-list",
        "log",
        "ls-files",
        "for-each-ref",
        "cat-file",
        "diff",
        "show",
        "ls-tree",
        # The remote steps write nothing in the git directory: they name the
        # remote by URL, so git keeps no tracking ref.
        "push",
        "ls-remote",
    }
)
# The subcommands that read the .gitignore files of the working tree
# (``ls-files`` only with ``--others``).
IGNORE_READERS = frozenset({"ls-files", "status", "add", "check-ignore"})
# The short options whose next argument is a value (a commit message), and
# the subcommands where it is a value. In ``log``, ``show`` and
# ``diff-tree``, ``-m`` is a flag with no value.
VALUE_SHORT = frozenset({"-m"})
VALUE_COMMANDS = frozenset({"commit"})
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


# The steps of ``Git.commit_files`` and ``Git.repair_index``. Only these
# methods run them. ``run`` refuses each of them: no tool of an agent can
# reach them.
INTERNAL_COMMANDS = frozenset(
    {
        "add",
        "hash-object",
        "unpack-objects",
        "check-ignore",
        "read-tree",
        "update-index",
        "write-tree",
        "commit-tree",
        "update-ref",
        "repack",
        "prune",
        "push",
        "ls-remote",
    }
)
# The internal steps that drop objects. They run only on a bare repository
# (the brain repository, TASK-200): the brain repository reads the objects
# of the agent repository through its alternates, so the agent repository
# must keep each object.
_BARE_ONLY = frozenset({"prune"})
# The most bytes of one ``unpack-objects`` step (``Git._store_blobs``). Its
# input is in memory next to the blobs, so a larger group goes blob by blob.
_PACK_BYTES = 4 * 1024 * 1024
# The protocols of ``push`` and ``ls-remote``. Each other protocol (file,
# ext, git, http) is refused (``protocol.allow=never``). A test names
# ``file`` to push to a local bare repository.
REMOTE_PROTOCOLS = ("https", "ssh")
# The time limit of one push and of one ls-remote.
PUSH_SECONDS = 120.0
# The error code of a push that the remote refused as no fast-forward, and
# the reasons of ``git push --porcelain`` that give it.
PUSH_REJECTED = "push_rejected"
_NOT_FAST_FORWARD = (b"(non-fast-forward)", b"(fetch first)")
LS_REMOTE_SECONDS = 30.0


def _protocol_config(protocols: Sequence[str]) -> tuple[str, ...]:
    """The ``-c`` options that allow ``protocols`` only."""
    return (
        "protocol.allow=never",
        *(f"protocol.{name}.allow=always" for name in protocols),
    )


def _work_tree(git: Git, args: Sequence[str]) -> tuple[str, ...]:
    """The ``--work-tree`` option of ``git <args>``: the tree, or for a bare
    repository the empty home folder (none for ``init``)."""
    if not git.bare:
        return (f"--work-tree={git.tree}",)
    if args and args[0] == "init":
        return ()
    return (f"--work-tree={git.home}",)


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
        # Git opens .mailmap without O_NONBLOCK for log and show, so a FIFO
        # with that name stalls them until the time limit.
        "log.mailmap=false",
        f"mailmap.file={os.devnull}",
        "mailmap.blob=",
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


# The paths of the code that a worker runs (``Git.code_identity``).
CODE_PATHS = ("src", "agent.toml", "env")
# The author of the first commit, and of each change of the app.
APP = Identity("app", "app@hagent.invalid")
# The pathspec of the whole tree without the brain folder (``repos/brain.py``):
# the app writes and commits it, so it is never a dirty file of the agent.
# The exclude ignores case, as ``brain.is_brain_path`` and the agent commit
# (``brain.is_brain_path``) do. So a path such as ``.HAGENT/x`` that the
# agent commit skips is not a dirty file either.
NOT_BRAIN = ("--", ":(top)", f":(top,exclude,icase){BRAIN_DIR}")
# The author of each commit of a protected file (design-code-first 7.2).
OPERATOR = Identity("operator", "operator@hagent.invalid")


# The stderr texts of ``git ls-remote`` (lower case) for a remote that
# refuses the read with no credential or has no such repository. GitHub
# answers 401 for a private repository and for a missing one, and git then
# asks for a user name, which the prompt settings refuse.
_REFUSED_READ = (
    "could not read username",
    "could not read password",
    "terminal prompts disabled",
    "authentication failed",
    "permission denied",
    "repository not found",
    "not found",
    "does not appear to be a git repository",
    "returned error: 401",
    "returned error: 403",
    "returned error: 404",
)


class GitError(RuntimeError):
    """A git command failed. ``code`` is a stable identifier."""

    def __init__(self, message: str, code: str = "git_failed") -> None:
        super().__init__(message)
        self.code = code


class BranchRefusedError(GitError):
    """A command would make, change or switch a branch."""

    def __init__(self, message: str) -> None:
        super().__init__(message, "branch_refused")


def refused_option(args: Sequence[str], command: str | None = None) -> str | None:
    """The first refused option of ``args`` before ``--``, or ``None``.

    An option matches with its value too (``--output=x``) and as a prefix
    that git accepts (``--out``). A short option also matches in a bundle
    (``-pO<file>``): git parse-options reads each letter of it. For a
    ``command`` in ``VALUE_COMMANDS``, the value of ``-m`` is a message, not
    an option. The pathspecs after ``--`` are not options.
    """
    values = command in VALUE_COMMANDS
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg == "--":
            return None
        if values and arg in VALUE_SHORT:
            skip = True
            continue
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if len(name) > 2 and any(  # noqa: PLR2004 - more than the dashes
                option.startswith(name) or name.startswith(option)
                for option in REFUSED_OPTIONS
            ):
                return arg
        elif arg.startswith("-") and any(
            short[1:] in arg[1:] for short in REFUSED_SHORT
        ):
            return arg
    return None


def odd_ignore_file(tree: Path) -> str | None:
    """The first ``.gitignore`` of ``tree`` that is not a regular file, or
    ``None``.

    Git opens each ``.gitignore`` of the tree without ``O_NONBLOCK``, so a
    FIFO with that name stalls each listing until the time limit. The walk
    uses ``lstat`` and follows no symlink. The top ``.git`` is skipped, as
    git skips it.
    """
    stack: list[tuple[Path, str]] = [(tree, "")]
    while stack:
        folder, prefix = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            if not prefix and entry.name == ".git":
                continue
            name = f"{prefix}{entry.name}"
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if entry.name == ".gitignore" and not stat.S_ISREG(info.st_mode):
                return name.encode("utf-8", "surrogateescape").decode(
                    "utf-8", "replace"
                )
            if stat.S_ISDIR(info.st_mode):
                stack.append((Path(entry.path), f"{name}/"))
    return None


def _kill(process: asyncio.subprocess.Process, *, group: bool = False) -> None:
    """Kill ``process``. With ``group``, kill its whole process group: the
    process started a session of its own (``git repack`` starts
    ``git pack-objects`` as a child)."""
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


# The size of one read of a capped output.
_CHUNK = 64 * 1024
# The most bytes of stderr that a capped run keeps.
_STDERR_KEEP = 64 * 1024


async def _read_capped(
    process: asyncio.subprocess.Process, cap: int
) -> tuple[bytes, bool]:
    """Read stdout up to ``cap + 1`` bytes. Kill the process when it writes
    more, and return True with the first ``cap + 1`` bytes."""
    stream = process.stdout
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = await stream.read(_CHUNK)
        if not chunk:
            return b"".join(chunks), False
        chunks.append(chunk)
        size += len(chunk)
        if size > cap:
            _kill(process)
            return b"".join(chunks)[: cap + 1], True


async def _drain(stream: asyncio.StreamReader | None) -> bytes:
    """Read all of ``stream`` and keep its first ``_STDERR_KEEP`` bytes."""
    if stream is None:
        return b""
    kept = b""
    while chunk := await stream.read(_CHUNK):
        if len(kept) < _STDERR_KEEP:
            kept += chunk[: _STDERR_KEEP - len(kept)]
    return kept


def _batch(out: bytes, count: int) -> list[bytes | None] | None:
    """The blobs of a ``cat-file --batch`` output with ``count`` answers:
    ``None`` for an object that does not exist or is no blob. ``None`` when
    the output has another form."""
    found: list[bytes | None] = []
    at = 0
    for _ in range(count):
        end = out.find(b"\n", at)
        if end < 0:
            return None
        head, at = out[at:end], end + 1
        if head.endswith(b" missing"):
            found.append(None)
            continue
        # <object> <type> <size>
        kind, _, size = head.partition(b" ")[2].partition(b" ")
        if not size.isdigit():
            return None
        stop = at + int(size)
        found.append(out[at:stop] if kind == b"blob" else None)
        at = stop + 1
    return found if at == len(out) else None


class Git:
    """Runs hardened git commands on one agent repository.

    ``git_dir`` is the git directory (app-owned, never in the sandbox).
    ``tree`` is the working tree. ``home`` is an empty app folder. ``ref``
    is the one branch of the repository (``main``). With ``bare``, the
    repository has no working tree: the command line names none (the brain
    repository, ``repos/brain_repo.py``, TASK-200).
    """

    def __init__(  # noqa: PLR0913 - keyword-only options
        self,
        git_dir: Path,
        tree: Path,
        home: Path,
        *,
        timeout: float = GIT_SECONDS,
        git: str = "git",
        ref: str = BRANCH_REF,
        bare: bool = False,
    ) -> None:
        self.git_dir = git_dir
        self.tree = tree
        self.home = home
        self.ref = ref
        self.bare = bare
        self._timeout = timeout
        self._git = git
        # Called with the new SHA after each commit that moves ``main``
        # (TASK-66.11: the push of the remote). It must not block.
        self.on_commit: Callable[[str], None] | None = None

    def sibling(self, git_dir: Path, *, ref: str, bare: bool) -> Git:
        """A runner of another git directory with the same tree, home, time
        limit and git command, and no ``on_commit`` callback."""
        return Git(
            git_dir,
            self.tree,
            self.home,
            timeout=self._timeout,
            git=self._git,
            ref=ref,
            bare=bare,
        )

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

    def argv(self, *args: str, config: Sequence[str] = ()) -> list[str]:
        """The full command line of ``git <args>``, with no check.

        ``run`` checks the subcommand. Tests use this to prove the options.
        """
        command = [
            self._git,
            "--no-pager",
            "--no-replace-objects",
            f"--git-dir={self.git_dir}",
            # A bare repository has no working tree, but git runs
            # ``read-tree`` and ``update-index`` on a temporary index only
            # with one: it gets the empty home folder, never the agent tree.
            # ``init --bare`` refuses the option.
            *_work_tree(self, args),
            # Read attributes from the empty tree, not from the working tree
            # or the index. A .gitattributes file in the tree then cannot
            # change the bytes that git stores (S1 of the task-66.2 review).
            f"--attr-source={EMPTY_TREE}",
        ]
        # A bare repository keeps no reflog: the work tree option of
        # ``_work_tree`` would turn the reflog on, and a reflog keeps the
        # objects that the squash of the brain repository removes.
        bare = ("core.logAllRefUpdates=false",) if self.bare else ()
        for option in (*hardened_options(self.tree), *bare, *config):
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
        refused = refused_option(args[1:], sub)
        if refused is not None:
            msg = f"git {sub} is refused with the option {refused[:100]!r}"
            raise GitError(msg, "git_refused")
        if sub == "commit" and any(
            a in {"--amend", "-C", "-c", "--reuse-message", "--reedit-message"}
            for a in args[1:]
        ):
            msg = "git commit may only add a new commit on top of main"
            raise GitError(msg, "git_refused")

    async def _exec(  # noqa: PLR0913 - one option for each kind of run
        self,
        args: tuple[str, ...],
        author: Identity | None,
        *,
        data: bytes | None = None,
        index: Path | None = None,
        internal: bool = False,
        max_output: int | None = None,
        seconds: float | None = None,
        group: bool = False,
        config: Sequence[str] = (),
        env: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes, bytes]:
        """Run one command. ``data`` goes to stdin. ``index`` is the index
        file. ``internal`` allows a subcommand of ``INTERNAL_COMMANDS``
        only: the steps of ``commit_files`` and ``repair_index``.
        ``max_output`` caps stdout: see ``run``. ``seconds`` replaces the
        time limit of the runner. With ``group``, git starts in a session of
        its own, and a stop kills its whole process group. ``config`` adds
        ``-c`` options after the hardened options. ``env`` adds variables to
        the environment (the credential of a remote step)."""
        if internal:
            if not args or args[0] not in INTERNAL_COMMANDS:
                msg = f"git {args[0] if args else ''} is not an internal step"
                raise GitError(msg, "git_refused")
            if args[0] in _BARE_ONLY and not self.bare:
                # The brain repository reads the objects of the agent
                # repository through its alternates: the agent repository
                # must never drop an object (TASK-200).
                msg = f"git {args[0]} runs only on the brain repository"
                raise GitError(msg, "git_refused")
        else:
            self.check_command(args)
        if args[0] in IGNORE_READERS and (args[0] != "ls-files" or "--others" in args):
            bad = await asyncio.to_thread(odd_ignore_file, self.tree)
            if bad is not None:
                msg = (
                    f"the working tree has a .gitignore that is not a regular "
                    f"file ({bad[:200]!r}); remove it first"
                )
                raise GitError(msg, "invalid_tree")
        if not self.available():
            msg = "the git command is not installed"
            raise GitError(msg, "git_missing")
        write = (
            contextlib.nullcontext() if args[0] in READ_COMMANDS else GIT_WRITES.write()
        )
        async with write:
            return await self._spawn(
                args,
                author,
                data=data,
                index=index,
                max_output=max_output,
                seconds=seconds,
                group=group,
                config=config,
                env=env,
            )

    async def _spawn(  # noqa: PLR0913 - the options of ``_exec``
        self,
        args: tuple[str, ...],
        author: Identity | None,
        *,
        data: bytes | None,
        index: Path | None,
        max_output: int | None,
        seconds: float | None,
        group: bool,
        config: Sequence[str],
        env: Mapping[str, str] | None = None,
    ) -> tuple[int, bytes, bytes]:
        """Start git and wait for it. ``_exec`` checks the command first."""
        full = self.environment(author)
        if index is not None:
            full["GIT_INDEX_FILE"] = str(index)
        if env:
            full |= env
        process = await asyncio.create_subprocess_exec(
            *self.argv(*args, config=config),
            env=full,
            cwd=self.home,
            stdin=asyncio.subprocess.DEVNULL
            if data is None
            else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=group,
        )
        limit = self._timeout if seconds is None else seconds
        try:
            async with asyncio.timeout(limit):
                if max_output is None:
                    out, err = await process.communicate(data)
                else:
                    (out, cut), err = await asyncio.gather(
                        _read_capped(process, max_output), _drain(process.stderr)
                    )
                    await process.wait()
                    if cut:
                        # The kill ends git: its exit code is no failure.
                        return 0, out, err
        except TimeoutError as exc:
            _kill(process, group=group)
            await _reap(process)
            msg = f"git {args[0]} took longer than {limit:.0f} seconds"
            raise GitError(msg, "git_timeout") from exc
        except BaseException:
            # A cancellation: git must end before the caller releases the
            # repository lock. Else ``stale.clear_stale`` of the next write
            # can remove a lock file that the killed git still holds.
            _kill(process, group=group)
            await _reap(process)
            raise
        return process.returncode or 0, out, err

    async def run(
        self,
        *args: str,
        author: Identity | None = None,
        max_output: int | None = None,
    ) -> bytes:
        """Run ``git <args>`` and return its output. Raise ``GitError``.

        With ``max_output``, the app reads stdout in chunks and keeps at most
        ``max_output + 1`` bytes. When git writes more, the app kills it and
        returns those bytes: a result longer than ``max_output`` is cut.
        """
        code, out, err = await self._exec(args, author, max_output=max_output)
        return self._checked(args, code, out, err)

    async def _internal(
        self,
        *args: str,
        author: Identity | None = None,
        data: bytes | None = None,
        index: Path | None = None,
    ) -> str:
        """Run one internal step and return its output as stripped text."""
        code, out, err = await self._exec(
            args, author, data=data, index=index, internal=True
        )
        return self._checked(args, code, out, err).decode().strip()

    @staticmethod
    def _checked(args: tuple[str, ...], code: int, out: bytes, err: bytes) -> bytes:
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
        branch = self.ref.removeprefix("refs/heads/")
        bare = ("--bare",) if self.bare else ()
        await self.run(
            "init", "--quiet", *bare, "--template=", f"--initial-branch={branch}"
        )

    async def head(self) -> str | None:
        """The commit SHA of ``main``, or ``None`` before the first commit."""
        loose = await self._loose()
        if loose is not None:
            return loose[0]
        if self.available() and await asyncio.to_thread(unborn, self.git_dir, self.ref):
            return None
        code, out, _ = await self._exec(
            ("rev-parse", "--verify", "--quiet", self.ref + "^{commit}"), None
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
        if head != f"ref: {self.ref}":
            msg = f"HEAD is {head!r}, not {self.ref!r}"
            raise BranchRefusedError(msg)
        if await asyncio.to_thread(only_branch, self.git_dir, self.ref):
            return
        others = [b for b in await self.branches() if b != self.ref]
        if others:
            msg = f"the repository has other branches: {', '.join(others)}"
            raise BranchRefusedError(msg)

    async def blob(self, path: str) -> bytes | None:
        """The content of ``path`` in the last commit of ``main``, or ``None``.

        ``cat-file`` reads the stored blob. It runs no filter.
        """
        code, out, _ = await self._exec(
            ("cat-file", "blob", f"{self.ref}:{path}"), None
        )
        return out if code == 0 else None

    async def blobs(self, paths: Collection[str]) -> dict[str, bytes | None]:
        """``blob`` of each of ``paths``, with one git process
        (``cat-file --batch``). No path may hold a line end."""
        names = list(paths)
        code, out, _ = await self._exec(
            ("cat-file", "--batch"),
            None,
            data="".join(f"{self.ref}:{p}\n" for p in names).encode(),
        )
        found = _batch(out, len(names)) if code == 0 else None
        if found is None:
            # A damaged object stops the whole batch: read each path alone.
            return {path: await self.blob(path) for path in names}
        return dict(zip(names, found, strict=True))

    async def store_blob(self, data: bytes) -> str:
        """Store ``data`` as a blob of the git directory and return its
        object ID (``hash-object -w --no-filters``). No ref names it: the
        repack removes no object, and ``gc.auto`` is off."""
        return await self._internal(
            "hash-object", "-w", "--no-filters", "--stdin", data=data
        )

    async def read_blob(self, sha: str) -> bytes | None:
        """The bytes of the blob ``sha``, or ``None``."""
        if not sha or not all(c in "0123456789abcdef" for c in sha):
            return None
        code, out, _ = await self._exec(("cat-file", "blob", sha), None)
        return out if code == 0 else None

    async def commit(self, author: Identity, message: str) -> str:
        """Commit each change of the tree on ``main`` (``add --all``) and
        return the new commit SHA.

        Only the first commit of the app uses it. ``commit_files`` makes
        each commit of a protected file.
        """
        await self.require_main()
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
        head = await self.head()
        if head is None:  # pragma: no cover - a commit makes a head
            msg = "the commit made no head"
            raise GitError(msg)
        self._committed(head)
        return head

    def _committed(self, sha: str) -> None:
        """Tell ``on_commit`` about a new commit. A failure of the callback
        never fails the commit."""
        if self.on_commit is None:
            return
        try:
            self.on_commit(sha)
        except Exception:
            _LOG.exception("the commit callback failed")

    async def commit_files(  # noqa: PLR0913 - keyword-only options
        self,
        author: Identity,
        message: str,
        files: Mapping[str, bytes],
        *,
        removed: Sequence[str] = (),
        reset_index: bool = False,
        executable: Collection[str] | None = None,
        seed: tuple[str, str] | None = None,
    ) -> str | None:
        """Commit ``files`` (path to bytes) on top of ``main``.

        The commit holds the given bytes, never the bytes in the tree. Code
        that changes the tree during the commit cannot change what the
        commit holds. No attribute and no filter applies. The steps:

        1. ``_store_blobs`` stores each blob from stdin, with no filter.
        2. A temporary index in the git directory gets the tree of ``main``
           (``read-tree``) and the new blobs (``update-index``).
        3. ``write-tree`` and ``commit-tree`` make the commit.
        4. ``update-ref`` moves ``main`` only if it still names the old
           commit.
        5. The index of the repository gets the new blobs of these paths,
           and loses the removed paths. Other staged changes stay.

        ``removed`` names paths that the commit removes. Each path of
        ``files`` in ``executable`` gets the mode 100755, each other path
        100644 (TASK-205). With no ``executable`` (the commits of the app
        and of the operator), each path keeps its mode of ``main``, and a
        new path gets 100644 (TASK-216). With
        ``reset_index``, step 5 makes the whole index of the repository name
        the tree of the new commit (``git.commit`` of the agent: the app
        never stages a change, so the index has no other content to keep).

        Return the new commit SHA, or ``None`` when ``main`` already holds
        these bytes. A failure of step 5 does not fail the commit, because
        ``main`` already holds it. The method logs the failure, and
        ``repair_index`` corrects the index at the next sync.

        A bare repository (the brain repository) has no index: step 5 does
        not run. With ``seed`` (a path prefix and a tree object), a branch
        with no commit gets a first commit with no parent. Its tree starts
        from the seed tree under the prefix, and the empty tree when the
        seed tree is empty. Without ``seed``, a branch with no commit
        raises ``GitError``.
        """
        await self.require_main()
        old = await self.head()
        if old is None and seed is None:
            msg = f"{self.ref} has no commit"
            raise GitError(msg)
        tree, cacheinfo = await self._tree_with(
            files, removed, executable, seed=None if old else seed
        )
        if old is None:
            if tree == EMPTY_TREE:
                return None
            parents: tuple[str, ...] = ()
            expected = "0" * len(tree)
        else:
            loose = await self._loose()
            current = (
                loose[1]
                if loose is not None and loose[0] == old
                else (await self.text("rev-parse", old + "^{tree}")).strip()
            )
            if tree == current:
                return None
            parents = ("-p", old)
            expected = old
        new = await self._internal(
            "commit-tree", tree, *parents, "-m", message, author=author
        )
        await self._internal("update-ref", "-m", message, self.ref, new, expected)
        self._committed(new)
        if self.bare:
            return new
        try:
            if reset_index:
                await self._internal("read-tree", self.ref)
            else:
                if cacheinfo:
                    await self._internal("update-index", "--add", *cacheinfo)
                if removed:
                    await self._internal(
                        "update-index",
                        *(a for path in removed for a in ("--force-remove", path)),
                    )
        except GitError as err:
            _LOG.warning(
                "main holds the commit %s, but the index update failed: %s",
                new,
                err,
            )
        return new

    async def main_executable(self, paths: Collection[str]) -> set[str]:
        """The paths of ``paths`` that have the mode 100755 in ``main``."""
        if not paths:
            return set()
        # Only the top parts of ``paths``: a brain commit names many files
        # of one folder, and the rest of the tree needs no scan.
        tops = sorted({path.split("/", 1)[0] for path in paths})
        specs = [f":(top,literal){top}" for top in tops]
        out = await self.run(
            "ls-tree", "-r", "-z", "--full-tree", self.ref, "--", *specs
        )
        found: set[str] = set()
        for record in out.split(b"\0"):
            meta, _, name = record.partition(b"\t")
            if meta.startswith(b"100755 "):
                path = name.decode("utf-8", "surrogateescape")
                if path in paths:
                    found.add(path)
        return found

    async def _tree_with(
        self,
        files: Mapping[str, bytes],
        removed: Sequence[str] = (),
        executable: Collection[str] | None = (),
        *,
        seed: tuple[str, str] | None = None,
    ) -> tuple[str, list[str]]:
        """The tree of ``main`` with ``files`` (path to bytes) and without
        ``removed``, and the ``--cacheinfo`` arguments of the files. A path
        in ``executable`` gets the mode 100755, each other file 100644.
        With ``executable`` ``None``, each path keeps its mode of ``main``.

        ``_store_blobs`` stores each blob from stdin, and a temporary index
        in the git directory builds the tree. Git reads no file of the
        working tree. With ``seed`` (a prefix and a tree object), the index
        starts from that tree under the prefix, not from the tree of the
        branch.
        """
        blobs = await self._store_blobs(files)
        if executable is None:
            executable = await self.main_executable(files.keys())
        cacheinfo = [
            arg
            for path, sha in blobs.items()
            for arg in (
                "--cacheinfo",
                f"{'100755' if path in executable else '100644'},{sha},{path}",
            )
        ]
        removals = [arg for path in removed for arg in ("--force-remove", path)]
        index = self.git_dir / f"index.hagent-{secrets.token_hex(8)}"
        try:
            if seed is None:
                await self._internal("read-tree", self.ref, index=index)
            elif seed[1] != EMPTY_TREE:
                await self._internal(
                    "read-tree", f"--prefix={seed[0]}", seed[1], index=index
                )
            if cacheinfo:
                await self._internal("update-index", "--add", *cacheinfo, index=index)
            if removals:
                await self._internal("update-index", *removals, index=index)
            tree = await self._internal("write-tree", index=index)
        finally:
            index.unlink(missing_ok=True)
        return tree, cacheinfo

    async def _store_blobs(self, files: Mapping[str, bytes]) -> dict[str, str]:
        """Store the bytes of each of ``files`` as a blob. Return the object
        ID of each path.

        Small files go together into one ``unpack-objects`` step: git gets
        the bytes from stdin, applies no filter and writes each blob as a
        loose object, as ``hash-object -w`` does. One file alone and a group
        above ``_PACK_BYTES`` go blob by blob, so the app holds no second
        copy of many bytes."""
        if len(files) < 2 or sum(map(len, files.values())) > _PACK_BYTES:  # noqa: PLR2004 - more than one file
            return {path: await self.store_blob(data) for path, data in files.items()}

        def pack() -> tuple[dict[str, str], bytes]:
            ids = {path: blob_id(data, len(EMPTY_TREE)) for path, data in files.items()}
            unique = {ids[path]: data for path, data in files.items()}
            return ids, blob_pack(unique.values())

        ids, data = await asyncio.to_thread(pack)
        await self._internal("unpack-objects", "-q", data=data)
        return ids

    async def repack(
        self,
        seconds: float = REPACK_SECONDS,
        *,
        local: bool = False,
        drop_unreachable: bool = False,
    ) -> None:
        """Pack each object of the git directory into one pack
        (``REPACK_ARGS``), with the hardened options and the time limit
        ``seconds`` and the configuration ``REPACK_CONFIG``. Raise
        ``GitError``.

        The caller holds the repository lock. The repack removes no object,
        also no object that no ref names. First it removes the temporary
        files of a repack that the time limit stopped. Git renames a new
        pack into place only when it is complete, and it deletes the old
        packs after that. So a stopped repack loses no object.

        With ``local`` (``-l``), the pack holds no object of an alternate
        object store: the brain repository does not copy the objects of the
        agent repository. With ``drop_unreachable`` (the squash of the brain
        repository only), the repack drops each object that no ref names,
        and ``prune --expire=now`` then removes such loose objects. The
        caller must hold the lock of each writer of the repository.
        """
        if drop_unreachable and not self.bare:
            msg = "only the brain repository can drop unreachable objects"
            raise GitError(msg, "git_refused")
        await asyncio.to_thread(self._remove_repack_temp)
        args: tuple[str, ...] = REPACK_ARGS
        if drop_unreachable:
            args = tuple(a for a in args if a != "--keep-unreachable")
        if local:
            args = (*args, "-l")
        code, out, err = await self._exec(
            args,
            None,
            internal=True,
            seconds=seconds,
            group=True,
            config=REPACK_CONFIG,
        )
        self._checked(args, code, out, err)
        if drop_unreachable:
            await self._internal("prune", "--expire=now")

    async def squash(self, author: Identity, message: str) -> str | None:
        """Replace the branch with one commit with no parent and the tree of
        its last commit. Return the new commit, or ``None`` for a branch
        with no commit. ``update-ref`` moves the branch only if it still
        names the old commit. The old commits stay as objects until a
        repack with ``drop_unreachable``."""
        old = await self.head()
        if old is None:
            return None
        tree = (await self.text("rev-parse", self.ref + "^{tree}")).strip()
        new = await self._internal("commit-tree", tree, "-m", message, author=author)
        await self._internal("update-ref", "-m", message, self.ref, new, old)
        return new

    def _remove_repack_temp(self) -> None:
        pack = self.git_dir / "objects" / "pack"
        if not pack.is_dir():
            return
        for pattern in REPACK_TEMP:
            for path in pack.glob(pattern):
                with contextlib.suppress(OSError):
                    if path.is_file() and not path.is_symlink():
                        path.unlink()

    async def push(  # noqa: PLR0913 - keyword-only options
        self,
        url: str,
        *,
        env: Mapping[str, str] | None = None,
        config: Sequence[str] = (),
        protocols: Sequence[str] = REMOTE_PROTOCOLS,
        seconds: float = PUSH_SECONDS,
        target: str | None = None,
        source: str | None = None,
    ) -> None:
        """Push ``source`` (a commit SHA; default the branch of the runner:
        ``main``, or ``brain`` of the brain repository) to the branch
        ``target`` (default: the branch of the runner) of the remote at
        ``url`` (TASK-66.11, TASK-228).

        No force: a remote that has other commits refuses the push. The app
        never fetches, so it never merges them. ``env`` and ``config`` carry
        the credential (``repos/remote.py``). Raise ``GitError``; the caller
        removes each secret from its text. A refusal because the remote
        branch is no ancestor of ``source`` has the code ``PUSH_REJECTED``.
        """
        dest = self.ref if target is None else target
        if not dest.startswith("refs/heads/") or dest.startswith("refs/heads/-"):
            msg = f"the push target {dest[:100]!r} is not a branch"
            raise GitError(msg, "git_refused")
        src = self.ref if source is None else source
        if source is not None and (
            len(source) not in {40, 64}
            or not all(c in "0123456789abcdef" for c in source)
        ):
            msg = f"the push source {source[:100]!r} is not a commit SHA"
            raise GitError(msg, "git_refused")
        args = (
            "push",
            "--quiet",
            "--porcelain",
            "--",
            url,
            f"{src}:{dest}",
        )
        code, out, err = await self._exec(
            args,
            None,
            internal=True,
            seconds=seconds,
            group=True,
            config=(*_protocol_config(protocols), *config),
            env=env,
        )
        if code != 0 and any(reason in out for reason in _NOT_FAST_FORWARD):
            text = out.decode("utf-8", errors="replace").strip()[:_ERROR_MAX]
            msg = f"git push was refused: {text}"
            raise GitError(msg, PUSH_REJECTED)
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
        when the remote refuses the read (it asks for a credential or
        denies it) or has no such repository. Each other failure (a network
        failure, a server error, a time limit) raises ``GitError``: the
        check has no result, and the caller must not take the remote as
        private (TASK-66.11.1, fail closed)."""
        args = ("ls-remote", "--quiet", "--heads", "--", url)
        code, _out, err = await self._exec(
            args,
            None,
            internal=True,
            seconds=seconds,
            group=True,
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

    async def tree_with(
        self,
        files: Mapping[str, bytes],
        removed: Sequence[str] = (),
        executable: Collection[str] = (),
    ) -> str:
        """The object ID of the tree of ``main`` with ``files`` and without
        ``removed``, and the mode 100755 for each path of ``executable``. No
        commit and no ref changes (``git.diff`` of the working tree)."""
        tree, _ = await self._tree_with(files, removed, executable)
        return tree

    async def code_identity(self, paths: Sequence[str] = CODE_PATHS) -> str:
        """The identity of the code in the tree: one git object ID for each
        of ``paths``, with the changes that no commit holds.

        A temporary index gets the tree of ``main`` and then each change of
        ``paths`` in the working tree (``add --all``, with the ignore rules
        of the tree). Untracked files thus count. The repository index
        does not change. The identity changes when the code that a new
        worker runs can change, and only then: a commit or a change of
        other paths (for example ``state/``) leaves it the same.

        Most turns change no code. ``git status`` then shows it, and the
        identity comes from ``main`` with no temporary index (TASK-236).

        ``GitError`` when an ignore rule names one of ``paths`` (for example
        ``src/``): git then does not show each change, so the caller must
        take the code as changed. Known gap: a rule for single files below
        a path (``src/*.py``) hides a new file, and the identity stays.
        """
        head = await self.head()
        if head is not None and await self._clean(paths):
            return await self._identity(head, paths)
        present = [
            p
            for p in paths
            if await asyncio.to_thread(os.path.lexists, self.tree / p)
            or (head is not None and await self._object(f"{head}:{p}") is not None)
        ]
        index = self.git_dir / f"index.hagent-{secrets.token_hex(8)}"
        try:
            if head is None:
                await self._internal("read-tree", "--empty", index=index)
            else:
                await self._internal("read-tree", BRANCH_REF, index=index)
            if present:
                await self._internal("add", "--all", "--", *present, index=index)
            tree = await self._internal("write-tree", index=index)
        finally:
            index.unlink(missing_ok=True)
        return await self._identity(tree, paths)

    async def _clean(self, paths: Sequence[str]) -> bool:
        """True when ``paths`` hold no change that no commit holds: the
        index and the working tree have the content of ``main``. False also
        when ``git status`` cannot tell: it fails (for example on a damaged
        index), or an ignore rule names one of ``paths``, so that it hides a
        change. The temporary index then gives the answer."""
        specs = (f":(top,literal){p}" for p in paths)
        try:
            if await self.run(
                "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *specs
            ):
                return False
            # 0: a rule names a path. 1: no rule does. Else: an error.
            code, _, _ = await self._exec(
                ("check-ignore", "--no-index", "--", *paths),
                None,
                internal=True,
            )
        except GitError as err:
            _LOG.debug("git cannot tell if the code is clean: %s", err)
            return False
        return code == 1

    async def _identity(self, tree: str, paths: Sequence[str]) -> str:
        """The object ID of each of ``paths`` in ``tree`` (a commit or a
        tree), or ``-`` for a path that it does not hold."""
        out = await self.run(
            "ls-tree",
            "-z",
            "--full-tree",
            tree,
            "--",
            *(f":(literal){p}" for p in paths),
        )
        ids: dict[str, str] = {}
        for record in out.decode("utf-8", "surrogateescape").split("\0"):
            # <mode> <type> <object>\t<path>
            meta, sep, name = record.partition("\t")
            if sep:
                ids[name] = meta.rsplit(" ", 1)[-1]
        return " ".join(f"{p}={ids.get(p, '-')}" for p in paths)

    async def object_id(self, name: str) -> str | None:
        """The object ID of ``name`` (for example ``<tree>:src``), or ``None``."""
        return await self._object(name)

    async def _object(self, name: str) -> str | None:
        """The object ID of ``name`` (for example ``<tree>:src``), or ``None``."""
        args = ("rev-parse", "--verify", "--quiet", name)
        code, out, _ = await self._exec(args, None)
        if code != 0:
            return None
        return out.decode().strip() or None

    async def repair_index(self, paths: Sequence[str]) -> tuple[str, ...]:
        """Make the index entry of each of ``paths`` name the blob of ``main``.

        A failed index update of ``commit_files`` or a crash can leave an
        old blob of a protected file in the index. A later plain
        ``git commit`` would then store the old content. This step reads
        each entry (``ls-files -s``), compares it with the blob of ``main``,
        and updates each entry that differs. Each path must exist in
        ``main``. Return the paths that it updated.
        """
        if not paths:
            return ()
        out = await self.run(
            "ls-files", "-s", "-z", "--", *(f":(literal){p}" for p in paths)
        )
        entries: dict[str, list[str]] = {}
        for record in out.split(b"\0"):
            if not record:
                continue
            meta, _, name = record.partition(b"\t")
            entries.setdefault(name.decode(), []).append(meta.decode())
        shas = (
            await self.text("rev-parse", *(f"{BRANCH_REF}:{p}" for p in paths))
        ).split()
        stale = [
            (path, sha)
            for path, sha in zip(paths, shas, strict=True)
            if entries.get(path) != [f"100644 {sha} 0"]
        ]
        if stale:
            cacheinfo = [
                arg
                for path, sha in stale
                for arg in ("--cacheinfo", f"100644,{sha},{path}")
            ]
            await self._internal("update-index", "--add", *cacheinfo)
        return tuple(path for path, _ in stale)

    async def dirty(self) -> bool:
        """True if the tree holds changes that no commit holds (``changes``)."""
        return bool(await self.changes())

    async def changes(self) -> list[tuple[str, str]]:
        """The changes that no commit holds: the two status letters and the
        path of each changed file (``git status --porcelain``). The brain
        paths do not count: only the app writes and commits them
        (``NOT_BRAIN``)."""
        out = await self.run(
            "status", "--porcelain=v1", "-z", "--untracked-files=all", *NOT_BRAIN
        )
        items = out.decode("utf-8", errors="replace").split("\0")
        found: list[tuple[str, str]] = []
        index = 0
        while index < len(items):
            item = items[index]
            index += 1
            if len(item) < 4:  # noqa: PLR2004 - two letters, a space, a path
                continue
            status = item[:2]
            found.append((status, item[3:]))
            if status[0] in {"R", "C"}:
                # A rename or a copy: the next item is the old path.
                index += 1
        return found
