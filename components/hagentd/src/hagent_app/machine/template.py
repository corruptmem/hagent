"""The template repository of a new machine agent (TASK-210.30,
design-machine section 19).

Terms:

- **Template repository**: a git repository that a new machine starts from.
  It holds a setup script, the code of an agent and an optional manifest.
- **Manifest**: the file ``hagent-machine.toml`` at the root of the template.
  It names the base, the setup script, the agent entry and the ports.
- **Pinned commit**: the commit that the page showed. The create names it,
  and the app builds the machine from it, never from a newer head.

Safety rules. The template is untrusted:

- The app fetches it on the host side with the hardened git command of the
  skill imports (``skills/fetch.py``): no system or user configuration, no
  hooks, no submodules, no redirects, no credential prompt, a byte limit
  and a time limit. Only ``https`` and ``ssh`` reach the network. ``file``
  works only for tests (``allow_file``); no API path sets it.
- Each host name resolves once. Every address must be public. git connects
  to a checked address: libcurl gets it for ``https``, and ssh gets it as
  ``HostName`` with the name as ``HostKeyAlias``.
- The app makes no checkout. It reads the tree with ``ls-tree`` and the
  manifest with ``cat-file``, and writes the tree into one tar file with
  ``git archive``. Nothing of the repository runs on the host.
- The deploy key of a private repository goes into a file with mode 0600 in
  a new folder with mode 0700. The folder goes after each step. The app
  removes the key from each error text.
- The setup script runs only inside the machine (``template_files.py``).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import ipaddress
import os
import re
import shlex
import tomllib
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from hagent_app.common.git_remote import RemoteUrlError, is_ssh, redact_lines
from hagent_app.common.git_remote import check_url as check_remote_url
from hagent_app.common.threads import run_to_end
from hagent_app.machine.ports import MAX_PORT, MAX_PORTS, MIN_PORT, NAME, RESERVED_PORTS
from hagent_app.skills.fetch import (
    GIT_MEMORY_BYTES,
    GIT_MEMORY_OPTIONS,
    GIT_OUTPUT_BYTES,
    FetchError,
    GitFetcher,
    _end,
    _folder_size,
    _kill,
    _read_errors,
    check_ref,
    check_repo_path,
    check_url,
    pin_order,
    resolve_public,
)

MANIFEST = "hagent-machine.toml"
SSH_PORT = 22
# The setup script of a template with no manifest, if the root holds it.
DEFAULT_SETUP = "setup.sh"
# The base of each machine: the default image of the install (section 3.5).
BASE = "debian-13"
BASE_LABEL = "Debian 13"
# The port modes of section 8. The manifest only tells the operator about the
# ports: the agent declares each port through ``/ports`` at run time.
PORT_MODES = ("ui", "api", "a2a", "webhook", "mcp")
MAX_MANIFEST_BYTES = 64 * 1024
# The files of one template: their number and the sum of their sizes.
MAX_TEMPLATE_FILES = 20_000
MAX_TEMPLATE_BYTES = 128 * 1024 * 1024
# The git data of one fetch on the disk of the host.
MAX_FETCH_BYTES = 256 * 1024 * 1024
# The tar file: the files, and a header and a padding for each one.
MAX_TAR_BYTES = MAX_TEMPLATE_BYTES + MAX_TEMPLATE_FILES * 2048
MAX_REFS = 200
MAX_LISTING_BYTES = 4 * 1024 * 1024
MAX_KEY_CHARS = 16 * 1024
GIT_SECONDS = 120.0
# The text of an error has at most this many characters.
_ERROR_CHARS = 600
_COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_KEY_FIRST = re.compile(r"^-----BEGIN ([A-Z0-9]+ )?PRIVATE KEY-----$")
_KEY_LAST = re.compile(r"^-----END ([A-Z0-9]+ )?PRIVATE KEY-----$")
_KEY_BODY = re.compile(r"^[A-Za-z0-9+/=:,\- ]*$")
_FILE_MODES = frozenset({"100644", "100755"})


class TemplateError(Exception):
    """The template cannot be used. ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Source:
    """A template URL that passed the checks. ``host`` and ``port`` are empty
    for a ``file`` URL."""

    url: str
    scheme: Literal["https", "ssh", "file"]
    host: str
    port: int


@dataclass(frozen=True, slots=True)
class Ref:
    """A branch or a tag of the template and its commit."""

    name: str
    kind: Literal["branch", "tag"]
    commit: str

    def to_data(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "commit": self.commit}


@dataclass(frozen=True, slots=True)
class Port:
    """A port that the template says its agent declares."""

    name: str
    mode: str
    port: int

    def to_data(self) -> dict[str, Any]:
        return {"name": self.name, "mode": self.mode, "port": self.port}


@dataclass(frozen=True, slots=True)
class Manifest:
    """What the template brings. ``found`` is false when the template has no
    manifest file."""

    found: bool = False
    base: str = BASE
    setup: str | None = None
    agent: str | None = None
    ports: tuple[Port, ...] = ()


@dataclass(frozen=True, slots=True)
class Preview:
    """What the page shows before the create."""

    url: str
    ref: str
    ref_kind: Literal["branch", "tag", "commit"]
    commit: str
    manifest: Manifest
    files: int
    bytes: int
    refs: tuple[Ref, ...] = ()
    default_ref: str | None = None
    skipped: tuple[str, ...] = field(default=())
    host_key: HostKey | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form of ``POST api/machine/template/check``."""
        return {
            "url": self.url,
            "ref": self.ref,
            "ref_kind": self.ref_kind,
            "commit": self.commit,
            "refs": [r.to_data() for r in self.refs],
            "default_ref": self.default_ref,
            "manifest": self.manifest.found,
            "base": {"name": self.manifest.base, "label": BASE_LABEL},
            "setup": self.manifest.setup,
            "agent": self.manifest.agent,
            "ports": [p.to_data() for p in self.manifest.ports],
            "files": self.files,
            "bytes": self.bytes,
            "skipped": list(self.skipped),
            "host_key": None if self.host_key is None else self.host_key.to_data(),
        }


@dataclass(frozen=True, slots=True)
class HostKey:
    """The SSH host key of a template host (review I4). ``first_use`` is
    true when the app saw the key for the first time in this check: the page
    shows its fingerprint, so that the person can compare it with the
    fingerprint that the host publishes."""

    host: str
    kind: str
    fingerprint: str
    first_use: bool

    def to_data(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "type": self.kind,
            "fingerprint": self.fingerprint,
            "first_use": self.first_use,
        }


def host_alias(source: Source) -> str:
    """The name of the host in the known hosts file, as ssh writes it."""
    return source.host if source.port == SSH_PORT else f"[{source.host}]:{source.port}"


def known_keys(path: Path, alias: str) -> list[tuple[str, str]]:
    """The keys of ``alias`` in the known hosts file: (type, base64)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    found: list[tuple[str, str]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and alias in parts[0].split(","):  # noqa: PLR2004 - host, type, key
            found.append((parts[1], parts[2]))
    return found


def fingerprint(blob: str) -> str:
    """The SHA256 fingerprint of a key, in the form of ``ssh-keygen -l``."""
    try:
        raw = base64.b64decode(blob, validate=True)
    except ValueError:
        return "SHA256:?"
    digest = base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
    return f"SHA256:{digest}"


# ------------------------------------------------------------------ checks


def check_source(url: Any, *, allow_file: bool = False) -> Source:
    """Check the form of a template URL: ``https://host/path``,
    ``ssh://[user@]host[:port]/path`` or ``user@host:path``. A user name or a
    password in an ``https`` URL is refused, because git writes the URL into
    its error text."""
    if not isinstance(url, str) or not url.strip():
        raise TemplateError("invalid_url", "the repository URL is empty")
    url = url.strip()
    if allow_file and url.startswith("file:///"):
        return Source(url, "file", "", 0)
    try:
        check_remote_url(url)
    except RemoteUrlError as err:
        raise TemplateError("invalid_url", str(err)) from None
    if is_ssh(url):
        host, port = _ssh_host(url)
        try:
            # The form check of the host: a name or a public IP literal.
            check_url(f"https://{_bracket(host)}/", schemes=("https",))
        except FetchError as err:
            raise TemplateError(err.code, err.message) from None
        return Source(url, "ssh", host, port)
    try:
        checked = check_url(url, schemes=("https",))
    except FetchError as err:
        raise TemplateError(err.code, err.message) from None
    return Source(checked.url, "https", checked.host, checked.port)


def _bracket(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _ssh_host(url: str) -> tuple[str, int]:
    if url.startswith("ssh://"):
        parts = urlsplit(url)
        try:
            port = parts.port or SSH_PORT
        except ValueError:
            raise TemplateError("invalid_url", "the SSH port is not valid") from None
        return (parts.hostname or "").lower(), port
    host = url.split("@", 1)[1].split(":", 1)[0]
    return host.lower(), SSH_PORT


def check_key(key: Any, source: Source) -> str | None:
    """Check a deploy key: the private key of an SSH key pair, in PEM or
    OpenSSH form, with no passphrase. ``None`` or empty: no key."""
    if key is None or key == "":
        return None
    if not isinstance(key, str):
        raise TemplateError("invalid_key", "the deploy key must be text")
    text = key.strip().replace("\r\n", "\n")
    lines = text.split("\n")
    if (
        len(text) > MAX_KEY_CHARS
        or len(lines) < 3  # noqa: PLR2004 - a first line, a body, a last line
        or not _KEY_FIRST.match(lines[0])
        or not _KEY_LAST.match(lines[-1])
        or not all(_KEY_BODY.match(line) for line in lines[1:-1])
    ):
        raise TemplateError(
            "invalid_key",
            "the deploy key must be the private key of an SSH key pair, from"
            " '-----BEGIN ... PRIVATE KEY-----' to its END line",
        )
    if source.scheme != "ssh":
        raise TemplateError(
            "invalid_key",
            "a deploy key works only with an SSH URL, for example"
            " git@github.com:owner/repo.git",
        )
    return text + "\n"


def check_commit(commit: Any) -> str:
    if not isinstance(commit, str) or not _COMMIT.match(commit):
        raise TemplateError("invalid_commit", "the commit is not a full commit ID")
    return commit


def _check_path(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip("/"):
        raise TemplateError("manifest_invalid", f"{name} must be a file path")
    try:
        return check_repo_path(value)
    except FetchError as err:
        raise TemplateError("manifest_invalid", f"{name}: {err.message}") from None


def _ports(value: Any) -> tuple[Port, ...]:
    if not isinstance(value, list) or len(value) > MAX_PORTS:
        msg = f"ports must be a list of at most {MAX_PORTS} tables"
        raise TemplateError("manifest_invalid", msg)
    found: list[Port] = []
    for item in value:
        if not isinstance(item, dict) or set(item) - {"name", "mode", "port"}:
            msg = "each port is a table with name, mode and port"
            raise TemplateError("manifest_invalid", msg)
        name, mode, port = item.get("name"), item.get("mode"), item.get("port")
        if not isinstance(name, str) or not NAME.match(name):
            msg = "a port name has 1 to 32 characters a-z, 0-9 and '-'"
            raise TemplateError("manifest_invalid", msg)
        if mode not in PORT_MODES:
            msg = f"the mode of port {name} is one of {', '.join(PORT_MODES)}"
            raise TemplateError("manifest_invalid", msg)
        if (
            not isinstance(port, int)
            or isinstance(port, bool)
            or not MIN_PORT <= port <= MAX_PORT
            or port in RESERVED_PORTS
        ):
            msg = f"port {name}: a number from 1024 to 65535, not 3128 or 3180"
            raise TemplateError("manifest_invalid", msg)
        if any(p.name == name for p in found):
            msg = f"the port name {name} is there twice"
            raise TemplateError("manifest_invalid", msg)
        found.append(Port(name, str(mode), port))
    return tuple(found)


def parse_manifest(text: str | None, files: Mapping[str, str]) -> Manifest:
    """Read the manifest. ``files`` maps each regular file of the template to
    its git mode. Without a manifest, ``setup.sh`` at the root is the setup
    script, and the default agent of the image runs."""
    if text is None:
        mode = files.get(DEFAULT_SETUP)
        return Manifest(setup=DEFAULT_SETUP if mode in _FILE_MODES else None)
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        msg = f"{MANIFEST} is not valid TOML: {err}"
        raise TemplateError("manifest_invalid", msg) from None
    unknown = set(data) - {"base", "setup", "agent", "ports"}
    if unknown:
        msg = f"{MANIFEST} has unknown keys: {', '.join(sorted(unknown))}"
        raise TemplateError("manifest_invalid", msg)
    base = data.get("base", BASE)
    if base != BASE:
        msg = f"the base {base!r} is not the base of this install ({BASE!r})"
        raise TemplateError("base_unknown", msg)
    setup = _check_path(data["setup"], "setup") if "setup" in data else None
    agent = _check_path(data["agent"], "agent") if "agent" in data else None
    for name, path in (("setup", setup), ("agent", agent)):
        if path is not None and files.get(path) not in _FILE_MODES:
            msg = f"{name} names {path}, which is not a file of the template"
            raise TemplateError("manifest_invalid", msg)
    if agent is not None and files[agent] != "100755" and not agent.endswith(".py"):
        msg = "the agent entry must be an executable file or a .py file"
        raise TemplateError("manifest_invalid", msg)
    ports = _ports(data.get("ports", []))
    return Manifest(True, BASE, setup, agent, ports)


def parse_refs(listing: str) -> list[Ref]:
    """The branches and the tags of ``git ls-remote --heads --tags``. An
    annotated tag takes the commit of its peeled line."""
    branches: dict[str, str] = {}
    tags: dict[str, str] = {}
    for line in listing.splitlines():
        commit, _, name = line.partition("\t")
        if not _COMMIT.match(commit):
            continue
        peeled = name.endswith("^{}")
        name = name.removesuffix("^{}")
        if name.startswith("refs/heads/"):
            found, short = branches, name.removeprefix("refs/heads/")
        elif name.startswith("refs/tags/"):
            found, short = tags, name.removeprefix("refs/tags/")
        else:
            continue
        with contextlib.suppress(FetchError):
            check_ref(short)
            if peeled or short not in found:
                found[short] = commit
    return [Ref(n, "branch", c) for n, c in branches.items()] + [
        Ref(n, "tag", c) for n, c in tags.items()
    ]


def _order(refs: list[Ref], default: str | None) -> list[Ref]:
    """The default branch first, then the branches by name, then the tags with
    the highest name first. At most ``MAX_REFS``."""
    branches = sorted(
        (r for r in refs if r.kind == "branch"),
        key=lambda r: (r.name != default, r.name),
    )
    tags = sorted((r for r in refs if r.kind == "tag"), key=_tag_key, reverse=True)
    return (branches + tags)[:MAX_REFS]


def _tag_key(ref: Ref) -> tuple[tuple[int, ...], str]:
    numbers = tuple(int(n) for n in re.findall(r"\d+", ref.name)[:4])
    return numbers, ref.name


# --------------------------------------------------------------------- git


@dataclass(frozen=True, slots=True)
class _Session:
    folder: Path
    env: dict[str, str]
    source: Source
    options: tuple[str, ...]
    secret: str | None
    known_hosts: Path | None = None
    keys_before: tuple[tuple[str, str], ...] = ()


class TemplateGit(GitFetcher):
    """Read a template repository with the git command. ``work_dir`` is the
    parent of the temporary folders. Tests pass ``allow_file`` and
    ``allow_private``."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        work_dir: Path | None = None,
        timeout: float = GIT_SECONDS,
        max_fetch_bytes: int = MAX_FETCH_BYTES,
        memory_bytes: int = GIT_MEMORY_BYTES,
        known_hosts: Path | None = None,
        allow_private: bool = False,
        allow_file: bool = False,
        git: str = "git",
    ) -> None:
        super().__init__(
            work_dir=work_dir,
            max_repo_bytes=max_fetch_bytes,
            timeout=timeout,
            memory_bytes=memory_bytes,
            allow_private=allow_private,
            allow_file=allow_file,
            git=git,
        )
        # The size limit of the tar file. Tests set a small one.
        self.max_tar_bytes = MAX_TAR_BYTES
        # The one known hosts file of the template hosts (review I4). The
        # first check of a host keeps its key; a later changed key fails.
        # ``None`` keeps a new file for each check (tests only).
        self.known_hosts = known_hosts

    def source(self, url: Any) -> Source:
        return check_source(url, allow_file=self._allow_file)

    async def preview(self, url: Any, ref: Any, key: Any = None) -> Preview:
        """Read the branches and tags, then the tree of ``ref`` (the default
        branch when ``ref`` is empty)."""
        source = self.source(url)
        secret = check_key(key, source)
        async with self._limit(), self._session(source, secret) as session:
            refs, default = await self._refs(session)
            name = ref if isinstance(ref, str) and ref else default
            if name is None:
                raise TemplateError("not_found", "the repository has no branch")
            name = _ref_name(name)
            chosen = next((r for r in refs if r.name == name), None)
            if chosen is None:
                msg = f"the repository has no branch or tag {name}"
                raise TemplateError("not_found", msg)
            repo = await self._fetch(session, chosen.commit, fallback=_full(chosen))
            preview = await self._inspect(session, repo, chosen.commit)
            host_key = await asyncio.to_thread(_host_key, session)
        return Preview(
            url=source.url,
            ref=chosen.name,
            ref_kind=chosen.kind,
            commit=chosen.commit,
            manifest=preview[0],
            files=preview[1],
            bytes=preview[2],
            refs=tuple(_order(refs, default)),
            default_ref=default,
            skipped=preview[3],
            host_key=host_key,
        )

    def checked_key(self, url: Any, key: Any) -> str | None:
        """The deploy key in the form that the app stores, or ``None``."""
        return check_key(key, self.source(url))

    async def build(  # noqa: PLR0913
        self,
        url: Any,
        ref: Any,
        commit: Any,
        key: Any,
        out: Path,
        *,
        ref_kind: Any = "branch",
    ) -> Preview:
        """Write the tree of the pinned ``commit`` into the tar file ``out``.
        Fail with ``template_moved`` when the repository does not give this
        commit any more."""
        source = self.source(url)
        secret = check_key(key, source)
        commit = check_commit(commit)
        name = _ref_name(ref)
        kind: Literal["branch", "tag", "commit"] = (
            ref_kind if ref_kind in {"branch", "tag", "commit"} else "branch"
        )
        fallback = {"branch": "refs/heads/", "tag": "refs/tags/"}.get(kind, "") + name
        async with self._limit(), self._session(source, secret) as session:
            repo = await self._fetch(session, commit, fallback=fallback)
            manifest, files, size, skipped = await self._inspect(session, repo, commit)
            await self._archive(session, repo, commit, out)
        return Preview(
            url=source.url,
            ref=name,
            ref_kind=kind,
            commit=commit,
            manifest=manifest,
            files=files,
            bytes=size,
            skipped=skipped,
        )

    # ------------------------------------------------------------ steps

    @contextlib.asynccontextmanager
    async def _limit(self) -> AsyncIterator[None]:
        """One time limit for the whole check or build, not one for each git
        command (review I6): a slow server cannot hold a slot for longer."""
        try:
            async with asyncio.timeout(self._timeout):
                yield
        except TimeoutError:
            msg = f"the template took longer than {self._timeout:.0f} seconds"
            raise TemplateError("timeout", msg) from None

    @contextlib.asynccontextmanager
    async def _session(
        self, source: Source, key: str | None
    ) -> AsyncIterator[_Session]:
        if not await asyncio.to_thread(self.available):
            raise TemplateError("git_missing", "the git command is not installed")
        addresses = await self._addresses(source)
        holder = await run_to_end(self._clone_folder)
        try:
            folder = Path(holder.name)
            env = self.environment(str(folder))
            options: list[str] = list(_OPTIONS)
            allow = source.scheme
            options.append(f"protocol.{allow}.allow=always")
            if source.scheme == "https" and addresses:
                pinned = ",".join(f"[{a}]" if ":" in a else a for a in addresses)
                options.append(
                    f"http.curloptResolve={source.host}:{source.port}:{pinned}"
                )
            known = self.known_hosts or folder / "known_hosts"
            before: tuple[tuple[str, str], ...] = ()
            if source.scheme == "ssh":
                before = tuple(
                    await asyncio.to_thread(known_keys, known, host_alias(source))
                )
                env["GIT_SSH_COMMAND"] = await asyncio.to_thread(
                    _ssh_setup, folder, source, addresses[0], key, known
                )
                env["GIT_SSH_VARIANT"] = "ssh"
            secret = key
            yield _Session(folder, env, source, tuple(options), secret, known, before)
        finally:
            await run_to_end(holder.cleanup)

    async def _addresses(self, source: Source) -> list[str]:
        if source.scheme == "file":
            return []
        try:
            ipaddress.ip_address(source.host)
        except ValueError:
            pass
        else:
            return [source.host]
        try:
            found = await resolve_public(
                source.host, source.port, allow_private=self._allow_private
            )
        except FetchError as err:
            raise TemplateError(err.code, err.message) from None
        return pin_order(found)

    def _command(self, session: _Session, *args: str) -> list[str]:
        command = [self._git]
        for option in session.options:
            command += ["-c", option]
        return [*command, *args]

    async def _run_git(  # noqa: PLR0913
        self,
        session: _Session,
        args: list[str],
        *,
        repo: Path | None = None,
        watch: bool = False,
        max_output: int = GIT_OUTPUT_BYTES,
        max_records: int | None = None,
    ) -> str:
        try:
            return await self._run(
                self._command(session, *args),
                session.env,
                repo=repo,
                watch=watch,
                max_output=max_output,
                max_records=max_records,
            )
        except FetchError as err:
            if any(text in err.message for text in _HOST_KEY_CHANGED):
                msg = (
                    f"the SSH host key of {session.source.host} is not the key"
                    " of the first check. Somebody can be between hagent and the"
                    " host. Check the key with the host; to trust a new key, an"
                    " administrator removes the old line from"
                    " machine-templates-known_hosts in the data folder"
                )
                raise TemplateError("host_key_changed", msg) from None
            raise TemplateError(err.code, _clean(err.message, session)) from None

    async def _refs(self, session: _Session) -> tuple[list[Ref], str | None]:
        url = session.source.url
        try:
            listing = await self._run_git(
                session,
                ["ls-remote", "--heads", "--tags", "--end-of-options", url],
                max_output=MAX_LISTING_BYTES,
            )
        except TemplateError as err:
            if err.code == "too_large":
                msg = "the repository has too many refs"
                raise TemplateError("too_large", msg) from None
            raise
        refs = parse_refs(listing)
        head = await self._run_git(
            session, ["ls-remote", "--symref", "--end-of-options", url, "HEAD"]
        )
        default = None
        for line in head.splitlines():
            target, _, name = line.partition("\t")
            if name == "HEAD" and target.startswith("ref: refs/heads/"):
                default = target.removeprefix("ref: refs/heads/")
        if default is None or not any(
            r.name == default and r.kind == "branch" for r in refs
        ):
            branches = [r.name for r in refs if r.kind == "branch"]
            default = next(
                (n for n in ("main", "master") if n in branches),
                branches[0] if branches else None,
            )
        return refs, default

    async def _fetch(self, session: _Session, commit: str, *, fallback: str) -> Path:
        """Fetch ``fallback`` (a branch or a tag) and check that it gives
        ``commit``. When the branch moved, fetch ``commit`` by its ID: many
        servers give a commit that a branch holds. Return the bare repository."""
        repo = session.folder / "repo.git"
        await self._run_git(
            session, ["init", "--quiet", "--bare", "--template=", str(repo)]
        )
        fetch = ["fetch", "--depth=1", "--no-tags", "--no-recurse-submodules"]
        fetch += ["--quiet", "--end-of-options", session.source.url]
        await self._run_git(session, [*fetch, fallback], repo=repo, watch=True)
        found = await self._head(session, repo)
        if found == commit:
            await self._check_size(repo)
            return repo
        try:
            await self._run_git(session, [*fetch, commit], repo=repo, watch=True)
        except TemplateError as err:
            if err.code == "too_large":
                raise
            raise _moved(fallback, found, commit) from None
        if await self._head(session, repo) != commit:
            raise _moved(fallback, found, commit)
        await self._check_size(repo)
        return repo

    async def _check_size(self, repo: Path) -> None:
        """The watch stops a long fetch. A short one can end before the
        watch looks: this check sees its size at the end."""
        if await asyncio.to_thread(_folder_size, repo) > self._max_repo_bytes:
            msg = f"the repository data is larger than {self._max_repo_bytes} bytes"
            raise TemplateError("too_large", msg)

    async def _head(self, session: _Session, repo: Path) -> str:
        return (
            await self._run_git(
                session, ["rev-parse", "--verify", "FETCH_HEAD^{commit}"], repo=repo
            )
        ).strip()

    async def _inspect(
        self, session: _Session, repo: Path, commit: str
    ) -> tuple[Manifest, int, int, tuple[str, ...]]:
        """The manifest, the number of files, their bytes and the skipped
        submodules of ``commit``."""
        too_many = (
            f"the template has more than {MAX_TEMPLATE_FILES} files or"
            f" {MAX_TEMPLATE_BYTES // (1024 * 1024)} MiB"
        )
        # The read stops at one record more than the limit (review B1): a
        # tree bomb never comes into memory.
        try:
            listing = await self._run_git(
                session,
                ["ls-tree", "-r", "-l", "-z", "--full-tree", commit],
                repo=repo,
                max_output=MAX_LISTING_BYTES * 4,
                max_records=MAX_TEMPLATE_FILES + 1,
            )
        except TemplateError as err:
            if err.code == "too_large":
                raise TemplateError("too_large", too_many) from None
            raise
        records = await asyncio.to_thread(_records, listing)
        files: dict[str, str] = {}
        blobs: dict[str, str] = {}
        skipped: list[str] = []
        count = total = 0
        for record in records:
            meta, _, path = record.partition("\t")
            parts = meta.split()
            if len(parts) != 4:  # noqa: PLR2004 - mode, type, object, size
                continue
            mode, kind, blob, size = parts
            if kind != "blob":
                skipped.append(path)
                continue
            count += 1
            total += int(size) if size.isdigit() else 0
            if mode in _FILE_MODES:
                files[path] = mode
                blobs[path] = blob
            if count > MAX_TEMPLATE_FILES or total > MAX_TEMPLATE_BYTES:
                raise TemplateError("too_large", too_many)
        text: str | None = None
        if MANIFEST in files:
            blob = blobs[MANIFEST]
            size_text = await self._run_git(
                session, ["cat-file", "-s", blob], repo=repo
            )
            if int(size_text.strip() or 0) > MAX_MANIFEST_BYTES:
                msg = f"{MANIFEST} is larger than {MAX_MANIFEST_BYTES} bytes"
                raise TemplateError("manifest_invalid", msg)
            text = await self._run_git(
                session,
                ["cat-file", "blob", blob],
                repo=repo,
                max_output=MAX_MANIFEST_BYTES,
            )
        return parse_manifest(text, files), count, total, tuple(skipped[:20])

    async def _archive(
        self, session: _Session, repo: Path, commit: str, out: Path
    ) -> None:
        """Write the tree of ``commit`` into ``out`` with a byte limit.
        ``git archive`` reads the tree only. The empty configuration defines
        no filter program, so no file of the repository runs.

        The attributes of the app (``info/attributes``) turn off each
        attribute that changes the archive: ``export-ignore``,
        ``export-subst``, the line ends, ``ident`` and filters. The file
        ``info/attributes`` comes before each ``.gitattributes`` of the tree,
        so the tar holds exactly the blobs that the check showed (review
        I1)."""
        info = repo / "info"
        await asyncio.to_thread(info.mkdir, exist_ok=True)
        await asyncio.to_thread((info / "attributes").write_text, ARCHIVE_ATTRIBUTES)
        command = [
            self._git,
            "-C",
            str(repo),
            *[part for o in session.options for part in ("-c", o)],
            "archive",
            "--format=tar",
            commit,
        ]
        process = await self.spawn(command, session.env)
        assert process.stdout is not None  # noqa: S101 - set by PIPE
        assert process.stderr is not None  # noqa: S101 - set by PIPE
        errors = asyncio.create_task(_read_errors(process.stderr))
        written = 0
        err = b""
        fd = await asyncio.to_thread(
            os.open, out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
        )
        try:
            while chunk := await process.stdout.read(1024 * 1024):
                written += len(chunk)
                if written > self.max_tar_bytes:
                    raise TemplateError("too_large", "the template is too large")
                await asyncio.to_thread(os.write, fd, chunk)
            await process.wait()
            err = await errors
        finally:
            await asyncio.to_thread(os.close, fd)
            if process.returncode is None:
                _kill(process)
                await asyncio.shield(_end(process))
            errors.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await errors
        if process.returncode != 0:
            text = err.decode("utf-8", errors="replace").strip()
            raise TemplateError("git_failed", _clean(f"git failed: {text}", session))


# The attributes of ``git archive``: no attribute of the repository changes
# the tar (review I1).
ARCHIVE_ATTRIBUTES = (
    "* -export-ignore -export-subst -text -eol -ident -filter -diff"
    " -working-tree-encoding\n"
)


def _records(listing: str) -> list[str]:
    """The NUL-ended records of ``ls-tree -z``. It runs in a thread."""
    return list(filter(None, listing.split("\0")))


# The options of each git command, in addition to those of ``environment``.
_OPTIONS = (
    "protocol.allow=never",
    "http.followRedirects=false",
    "core.hooksPath=" + os.devnull,
    "core.fsmonitor=false",
    "credential.helper=",
    "submodule.recurse=false",
    "fetch.recurseSubmodules=false",
    "transfer.fsckObjects=true",
    # Keep a fetch in one pack file, so that the byte watch sees it grow.
    "fetch.unpackLimit=1",
    "http.lowSpeedLimit=1000",
    "http.lowSpeedTime=20",
    "core.autocrlf=false",
    *GIT_MEMORY_OPTIONS,
)


def _ssh_setup(
    folder: Path, source: Source, address: str, key: str | None, known: Path
) -> str:
    """Write the key into ``folder``. Return the ``GIT_SSH_COMMAND``. The
    first connection to a host keeps its key in ``known`` (trust on first
    use; the page shows the fingerprint). A later changed key fails."""
    known.parent.mkdir(parents=True, exist_ok=True)
    known.touch(mode=0o600)
    argv = [
        "ssh",
        "-F",
        os.devnull,
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "IdentityAgent=none",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f"UserKnownHostsFile={known}",
        "-o",
        f"HostKeyAlias={host_alias(source)}",
        "-o",
        f"HostName={address}",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "ProxyCommand=none",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "ClearAllForwardings=yes",
    ]
    if key is not None:
        path = folder / "key"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(key)
        argv += ["-i", str(path)]
    return shlex.join(argv)


# The texts of ssh for a host key that is not the known key.
_HOST_KEY_CHANGED = (
    "REMOTE HOST IDENTIFICATION HAS CHANGED",
    "Host key verification failed",
)


def _host_key(session: _Session) -> HostKey | None:
    """The host key of an SSH check, read after the first connection."""
    if session.source.scheme != "ssh" or session.known_hosts is None:
        return None
    alias = host_alias(session.source)
    keys = known_keys(session.known_hosts, alias)
    if not keys:
        return None
    new = [k for k in keys if k not in session.keys_before]
    kind, blob = new[0] if new else keys[0]
    return HostKey(session.source.host, kind, fingerprint(blob), bool(new))


def _ref_name(ref: Any) -> str:
    if not isinstance(ref, str):
        raise TemplateError("invalid_ref", "the branch or tag is missing")
    try:
        return check_ref(ref)
    except FetchError as err:
        raise TemplateError("invalid_ref", err.message) from None


def _full(ref: Ref) -> str:
    prefix = "refs/heads/" if ref.kind == "branch" else "refs/tags/"
    return prefix + ref.name


def _moved(ref: str, found: str, commit: str) -> TemplateError:
    return TemplateError(
        "template_moved",
        f"{ref} is now at {found[:7]}, and the repository does not give the"
        f" commit {commit[:7]} that the page showed. Check the template again.",
    )


def _clean(text: str, session: _Session) -> str:
    """The text of a git error without the key, the temporary folder and
    the pinned addresses, cut to a short length."""
    text = redact_lines(text, session.secret).replace(str(session.folder), "<tmp>")
    return text[:_ERROR_CHARS]
