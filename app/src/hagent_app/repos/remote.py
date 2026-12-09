"""The remote of an agent repository (TASK-66.11, design-code-first 21).

Terms:

- **Remote**: a git repository on another host that gets a copy of
  ``main`` after each commit. ``RemoteConfig`` holds its URL and the two
  switches of the operator: ``push`` and ``allow_public``.
- **Push secret**: the credential of the push (``PushSecret``): a token
  for one repository (HTTPS) or a deploy key for one agent (SSH).
- **Public remote**: a remote that ``git ls-remote`` reads with no
  credential. The repository holds details of the home, so the app pushes
  to a public remote only when the operator sets ``allow_public``.

Rules:

- The URL is ``https://host/path``, ``ssh://[user@]host[:port]/path`` or
  ``user@host:path``. Each other form is refused: a local path, ``file:``,
  ``ext::``, ``git:`` and plain ``http:``. A URL with a password or a token
  in it is refused, because git writes the URL into its error text.
- The secret never goes on the command line, into the URL, into the git
  configuration or into the tree. ``credential`` gives it to git:

  - A token: an app-owned ``GIT_ASKPASS`` program reads it from the
    environment of the git process. Only the app user (and root) can read
    that environment.
  - A key: a file with mode 0600 in a new folder with mode 0700 under the
    scratch folder of the app, outside the tree. ``GIT_SSH_COMMAND`` names
    it. The folder goes when the push ends.

- ``redact`` removes the secret from each error text before the app keeps
  or logs it.
- The state of the push is app-owned JSON in the git directory
  (``PUSH_FILE``). The code of the agent cannot change it.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import tempfile
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

# The state of the push of one repository, in the git directory.
PUSH_FILE = "hagent-push.json"
# The user name that a token push gives git. GitHub takes any name with a
# fine-grained token. Another host can need another name.
TOKEN_USER = "x-access-token"  # noqa: S105 - a user name, not a secret
# The environment variables of the askpass program.
_ENV_USER = "HAGENT_PUSH_USER"
_ENV_TOKEN = "HAGENT_PUSH_TOKEN"  # noqa: S105 - the name of a variable
_ASKPASS = """#!/bin/sh
case "$1" in
  Username*) printf '%s\\n' "$HAGENT_PUSH_USER" ;;
  *) printf '%s\\n' "$HAGENT_PUSH_TOKEN" ;;
esac
"""
# ``user@host:path`` (the scp form of an SSH URL).
_SCP = re.compile(
    r"^(?P<user>[A-Za-z0-9._-]+)@(?P<host>[A-Za-z0-9.-]+):(?P<path>[^:].*)$"
)
_HOST = re.compile(r"^[A-Za-z0-9.-]+$")
MAX_URL_CHARS = 2048
# As ``code/redaction.py`` (not imported: that package loads the runtime).
REDACTED = "[redacted]"
MIN_SECRET_CHARS = 8
# The SSH options of each remote step: no prompt, no user configuration and
# only the known hosts file of the app.
_SSH_OPTIONS = ("-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes")

Visibility = Literal["public", "private"]


class RemoteUrlError(ValueError):
    """A remote URL that the app refuses."""


def check_url(url: str, *, local: bool = False) -> str:
    """Return ``url`` when it is an allowed remote URL. Raise
    ``RemoteUrlError`` with the reason. ``local`` also allows a
    ``file:///`` URL: the test transport only."""
    if not url or len(url) > MAX_URL_CHARS:
        msg = f"the remote URL must have 1 to {MAX_URL_CHARS} characters"
        raise RemoteUrlError(msg)
    if url != url.strip() or any(c.isspace() or not c.isprintable() for c in url):
        msg = "the remote URL must not hold a space or a control character"
        raise RemoteUrlError(msg)
    if url.startswith("-"):
        msg = "the remote URL must not start with '-'"
        raise RemoteUrlError(msg)
    scp = _SCP.match(url)
    if scp is not None and "/" not in scp["user"]:
        return url
    parts = urlsplit(url)
    if local and parts.scheme == "file" and not parts.netloc and parts.path:
        return url
    if parts.scheme not in {"https", "ssh"}:
        msg = "the remote URL must be https://, ssh:// or user@host:path"
        raise RemoteUrlError(msg)
    if not parts.hostname or not _HOST.fullmatch(parts.hostname):
        msg = "the remote URL has no valid host"
        raise RemoteUrlError(msg)
    if parts.password is not None or (parts.scheme == "https" and parts.username):
        msg = (
            "the remote URL must not hold a user name, a password or a token; "
            "the secret goes in the secret store"
        )
        raise RemoteUrlError(msg)
    if parts.query or parts.fragment or parts.path in {"", "/"}:
        msg = "the remote URL must name a repository path, with no query"
        raise RemoteUrlError(msg)
    return url


def is_ssh(url: str) -> bool:
    """True for an SSH remote URL."""
    return url.startswith("ssh://") or _SCP.match(url) is not None


def anonymous_url(url: str) -> str:
    """The URL of the public check: the HTTPS form of the repository.

    An SSH remote always asks for a key, so the check reads the HTTPS URL
    of the same host and path (``git@host:owner/repo.git`` gives
    ``https://host/owner/repo.git``). This holds for the common hosts. For
    a host that serves HTTPS on another name, the check answers
    ``private``.
    """
    scp = _SCP.match(url)
    if scp is not None:
        return f"https://{scp['host']}/{scp['path'].lstrip('/')}"
    parts = urlsplit(url)
    if parts.scheme == "ssh":
        return f"https://{parts.hostname}{parts.path}"
    return url


@dataclass(frozen=True, slots=True)
class RemoteConfig:
    """The remote of one agent. ``push`` turns the push on.
    ``allow_public`` is the second confirmation of the operator for a
    public remote."""

    url: str
    push: bool = True
    allow_public: bool = False


@dataclass(frozen=True, slots=True)
class PushSecret:
    """The credential of a push: a ``token`` (HTTPS) or an SSH ``key`` (the
    private key in OpenSSH form)."""

    kind: Literal["token", "key"]
    value: str = field(repr=False)
    user: str = TOKEN_USER


def redact(text: str, secret: PushSecret | None) -> str:
    """``text`` with each line of the secret replaced."""
    if secret is None:
        return text
    for line in (secret.value, *secret.value.splitlines()):
        part = line.strip()
        if len(part) >= MIN_SECRET_CHARS and part in text:
            text = text.replace(part, REDACTED)
    return text


@dataclass(frozen=True, slots=True)
class Credential:
    """The environment and the ``-c`` options of one remote step."""

    env: dict[str, str]
    config: tuple[str, ...] = ()


def ssh_command(known_hosts: Path, key: Path | None) -> str:
    """The ``GIT_SSH_COMMAND`` of a remote step. A new host key goes into
    ``known_hosts`` at the first push (trust on first use), and a changed
    key fails each later push."""
    argv = [
        "ssh",
        *_SSH_OPTIONS,
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
    ]
    argv += ["-o", "IdentityAgent=none"]
    if key is not None:
        argv += ["-i", str(key)]
    return shlex.join(argv)


@contextlib.contextmanager
def credential(
    secret: PushSecret | None, scratch: Path, known_hosts: Path
) -> Iterator[Credential]:
    """The credential of one remote step, in a new folder under
    ``scratch``. The folder goes at the end, also on an error. With no
    secret: no credential (the public check)."""
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="push-", dir=scratch))
    try:
        env = {"GIT_SSH_COMMAND": ssh_command(known_hosts, None)}
        if secret is not None and secret.kind == "token":
            program = folder / "askpass"
            fd = os.open(program, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
            with os.fdopen(fd, "w") as out:
                out.write(_ASKPASS)
            env |= {
                "GIT_ASKPASS": str(program),
                _ENV_USER: secret.user,
                _ENV_TOKEN: secret.value,
            }
        elif secret is not None:
            key = folder / "key"
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as out:
                out.write(secret.value.strip() + "\n")
            env["GIT_SSH_COMMAND"] = ssh_command(known_hosts, key)
        yield Credential(env)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@dataclass(frozen=True, slots=True)
class PushState:
    """The state of the push of one repository (``PUSH_FILE``).

    - ``url``: the remote of the last attempt. A new URL starts a new
      public check.
    - ``pushed``: the commit of ``main`` that the remote holds, and
      ``pushed_at``.
    - ``error``: the error of the last attempt (no secret in it), or
      ``None`` after a push that worked. ``failures`` counts the attempts
      that failed in a row, and ``retry_at`` is the time of the next one.
    - ``visibility``: the result of the last public check, at
      ``checked_at``. ``changed_at``: the time of the last change of the
      result (the warning of the daily check).
    """

    url: str | None = None
    pushed: str | None = None
    pushed_at: str | None = None
    attempt_at: str | None = None
    error: str | None = None
    failures: int = 0
    retry_at: str | None = None
    visibility: Visibility | None = None
    checked_at: str | None = None
    changed_at: str | None = None

    def to_data(self) -> dict[str, Any]:
        return asdict(self)

    def but(self, **changes: Any) -> PushState:
        return replace(self, **changes)


def load_state(git_dir: Path) -> PushState:
    """The stored state, or the empty state for a missing or damaged
    file."""
    try:
        data = json.loads((git_dir / PUSH_FILE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return PushState()
    if not isinstance(data, dict):
        return PushState()
    names = {f.name for f in fields(PushState)}
    try:
        return PushState(**{k: v for k, v in data.items() if k in names})
    except TypeError:
        return PushState()


def store_state(git_dir: Path, state: PushState) -> None:
    """Write the state in one step (a new file, then a rename)."""
    path = git_dir / PUSH_FILE
    temp = path.with_name(f".{PUSH_FILE}.{os.getpid()}")
    temp.write_text(json.dumps(state.to_data(), sort_keys=True), encoding="utf-8")
    temp.chmod(0o600)
    temp.replace(path)
