"""Safe fetch of skills from a URL or a Git repository (design section 13.7).

The operator names the source. The app fetches it. Terms:

- **SSRF** (server-side request forgery): a request that the app sends to
  an address that the operator should not reach through it, for example
  the Supervisor, HA Core or another host on the local network.
- **Public address**: an IP address that ``ipaddress`` marks as global.
  An IPv4-mapped IPv6 address counts as its IPv4 address.

The rules:

- HTTPS only. A URL with a user name or a password fails.
- The host name resolves once for each connection. Every address must be
  public, or the fetch fails. The connection goes to a checked address
  (``PublicResolver`` for HTTP, ``http.curloptResolve`` for Git).
- An HTTP redirect goes through the same checks. At most
  ``MAX_REDIRECTS`` redirects.
- ``HttpFetcher`` can take a list of hosts. It then sends a request to
  these hosts only, also after a redirect (``skills/github.py``).
- A request names no person and no install: the user agent is ``hagent``.
- Each fetch has a byte limit and a time limit.
- Git runs with no system or user configuration, no credential prompts,
  no hooks, no submodules, no redirects, and the ``https`` protocol only.

Tests pass ``allow_private`` or ``allow_file`` to the constructors. No API
path can set them.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import re
import shutil
import socket
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult

from hagent_app.common.threads import run_to_end

MAX_DOWNLOAD_BYTES = 5 * 1024 * 1024
MAX_REPO_BYTES = 50 * 1024 * 1024
# The most blob bytes that one Git import reads into memory. The same
# limit as the uncompressed data of an archive (``MAX_ARCHIVE_BYTES``).
MAX_READ_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
FETCH_SECONDS = 30.0
# The user agent of each request. It is generic on purpose: no version, no
# name and no address of the operator.
USER_AGENT = "hagent"
GIT_SECONDS = 90.0
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,199}$")
_GIT_OUTPUT_MAX = 4000
_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(\.{_LABEL})*\.?$")


class FetchError(Exception):
    """A fetch failed or a check refused it. ``code`` is stable."""

    def __init__(self, message: str, code: str = "fetch_failed") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class HttpStatusError(FetchError):
    """The server answered with another status than 200. ``headers`` holds
    the headers of the answer with names in lower case."""

    def __init__(self, status: int, headers: Mapping[str, str]) -> None:
        super().__init__(f"the server answered with HTTP {status}", "http_error")
        self.status = status
        self.headers = {k.lower(): v for k, v in headers.items()}


def check_address(address: str, *, allow_private: bool = False) -> None:
    """Refuse an IP address that is not public."""
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError as err:
        msg = f"not an IP address: {address!r}"
        raise FetchError(msg, "address_refused") from err
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = parsed
    if isinstance(parsed, ipaddress.IPv6Address):
        ip = _embedded(parsed)
    if allow_private:
        return
    if ip is None or not ip.is_global or ip.is_multicast:
        msg = f"the address {address} is not a public address"
        raise FetchError(msg, "address_refused")


_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.IPv6Network("64:ff9b:1::/48")
_IPV4_COMPATIBLE = ipaddress.IPv6Network("::/96")


def _embedded(
    ip: ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address to check for an IPv6 address that carries an IPv4 address.

    - IPv4-mapped (``::ffff:a.b.c.d``) and NAT64 (``64:ff9b::/96``): the
      embedded IPv4 address.
    - 6to4 (``2002::/16``): the embedded IPv4 address.
    - Local-use NAT64 (``64:ff9b:1::/48``), IPv4-compatible (``::/96``)
      and Teredo: ``None``, so the check refuses it.
    """
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip in _NAT64_LOCAL or ip in _IPV4_COMPATIBLE or ip.teredo is not None:
        return None
    if ip.sixtofour is not None:
        return ip.sixtofour
    return ip


def _ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class CheckedUrl:
    """A URL that passed the static checks."""

    url: str
    scheme: str
    host: str
    port: int


def check_url(
    url: str, *, schemes: tuple[str, ...] = ("https",), allow_private: bool = False
) -> CheckedUrl:
    """Check the form of a URL. An IP literal host must be public."""
    if not isinstance(url, str) or len(url) > 2000 or url.startswith("-"):  # noqa: PLR2004
        msg = "the URL must be a string of at most 2000 characters"
        raise FetchError(msg, "invalid_url")
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as err:
        msg = f"not a valid URL: {err}"
        raise FetchError(msg, "invalid_url") from err
    scheme = parts.scheme.lower()
    if scheme not in schemes:
        msg = f"the URL must use {' or '.join(schemes)}"
        raise FetchError(msg, "invalid_url")
    if parts.username is not None or parts.password is not None:
        msg = "the URL must not hold a user name or a password"
        raise FetchError(msg, "invalid_url")
    host = (parts.hostname or "").lower()
    if scheme != "file" and not host:
        msg = "the URL has no host"
        raise FetchError(msg, "invalid_url")
    if host and _ip_literal(host):
        check_address(host, allow_private=allow_private)
    elif host and not _HOST.fullmatch(host):
        msg = (
            "the host name must use ASCII letters, digits, hyphens and dots. "
            "Write an international name in its punycode form (xn--)"
        )
        raise FetchError(msg, "invalid_url")
    default = {"https": 443, "http": 80}.get(scheme, 0)
    return CheckedUrl(url.strip(), scheme, host, port or default)


async def resolve_public(
    host: str, port: int, *, allow_private: bool = False
) -> list[tuple[int, str]]:
    """Resolve a host name. Every address must be public.

    Return the (family, address) pairs. Raise ``FetchError``.
    """
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(
            host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
    except OSError as err:
        msg = f"cannot resolve {host}: {err}"
        raise FetchError(msg, "resolve_failed") from err
    found: list[tuple[int, str]] = []
    for family, _type, _proto, _name, sockaddr in infos:
        address = str(sockaddr[0])
        check_address(address, allow_private=allow_private)
        if (family, address) not in found:
            found.append((family, address))
    if not found:
        msg = f"{host} has no address"
        raise FetchError(msg, "resolve_failed")
    return found


class PublicResolver(AbstractResolver):
    """An aiohttp resolver that returns only public addresses.

    aiohttp connects to the addresses that this resolver returns, so the
    check and the connection use the same addresses. aiohttp skips the
    resolver for an IP literal host: ``check_url`` checks those.
    """

    def __init__(self, *, allow_private: bool = False) -> None:
        self._allow_private = allow_private

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        """Resolve ``host``. Raise ``OSError`` if an address is not public."""
        del family
        try:
            found = await resolve_public(host, port, allow_private=self._allow_private)
        except FetchError as err:
            raise OSError(err.message) from err
        return [
            ResolveResult(
                hostname=host,
                host=address,
                port=port,
                family=fam,
                proto=socket.IPPROTO_TCP,
                flags=socket.AI_NUMERICHOST,
            )
            for fam, address in found
        ]

    async def close(self) -> None:
        """Nothing to release."""


@dataclass(frozen=True, slots=True)
class Download:
    """The body of a fetch and the final URL after redirects."""

    url: str
    data: bytes


class HttpFetcher:
    """Fetch one URL with the SSRF checks, a byte limit and a time limit.

    ``hosts`` limits the requests to these ``host:port`` values. ``None``
    allows each public host.
    """

    def __init__(
        self,
        *,
        max_bytes: int = MAX_DOWNLOAD_BYTES,
        timeout: float = FETCH_SECONDS,
        allow_private: bool = False,
        schemes: tuple[str, ...] = ("https",),
        hosts: frozenset[str] | None = None,
    ) -> None:
        self.max_bytes = max_bytes
        self.hosts = hosts
        self._timeout = timeout
        self._allow_private = allow_private
        self._schemes = schemes

    async def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> Download:
        """Fetch ``url``. Follow at most ``MAX_REDIRECTS`` redirects.
        ``max_bytes`` makes the byte limit of this fetch lower."""
        limit = self.max_bytes if max_bytes is None else min(max_bytes, self.max_bytes)
        try:
            async with asyncio.timeout(self._timeout):
                return await self._get(url, headers or {}, limit)
        except TimeoutError as err:
            msg = f"the fetch took longer than {self._timeout:.0f} seconds"
            raise FetchError(msg, "timeout") from err

    def _check(self, url: str) -> CheckedUrl:
        """The checks of one request: the URL itself and each redirect."""
        checked = check_url(
            url, schemes=self._schemes, allow_private=self._allow_private
        )
        if self.hosts is not None and f"{checked.host}:{checked.port}" not in (
            self.hosts
        ):
            msg = f"the app does not send this request to {checked.host}"
            raise FetchError(msg, "host_refused")
        return checked

    async def _get(self, url: str, headers: Mapping[str, str], limit: int) -> Download:
        connector = aiohttp.TCPConnector(
            resolver=PublicResolver(allow_private=self._allow_private),
            use_dns_cache=False,
            force_close=True,
        )
        async with aiohttp.ClientSession(
            connector=connector, trust_env=False, cookie_jar=aiohttp.DummyCookieJar()
        ) as session:
            current = url
            for _ in range(MAX_REDIRECTS + 1):
                checked = self._check(current)
                try:
                    async with session.get(
                        checked.url,
                        allow_redirects=False,
                        headers={
                            "Accept": "*/*",
                            "User-Agent": USER_AGENT,
                            **headers,
                        },
                    ) as response:
                        if response.status in {301, 302, 303, 307, 308}:
                            location = response.headers.get("Location")
                            if not location:
                                msg = "a redirect has no Location header"
                                raise FetchError(msg)
                            current = urljoin(checked.url, location)
                            continue
                        if response.status != 200:  # noqa: PLR2004
                            raise HttpStatusError(response.status, response.headers)
                        return Download(checked.url, await self._read(response, limit))
                except aiohttp.ClientError as err:
                    msg = f"the fetch failed: {err}"
                    raise FetchError(msg) from err
            msg = f"more than {MAX_REDIRECTS} redirects"
            raise FetchError(msg, "too_many_redirects")

    async def _read(self, response: aiohttp.ClientResponse, limit: int) -> bytes:
        length = response.content_length
        if length is not None and length > limit:
            msg = f"the download is larger than {limit} bytes"
            raise FetchError(msg, "too_large")
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.content.iter_chunked(64 * 1024):
            total += len(chunk)
            if total > limit:
                msg = f"the download is larger than {limit} bytes"
                raise FetchError(msg, "too_large")
            chunks.append(chunk)
        return b"".join(chunks)


@dataclass(frozen=True, slots=True)
class GitEntry:
    """One file of a Git tree: path, blob ID, mode and size."""

    path: str
    blob: str
    mode: str
    size: int


@dataclass(frozen=True, slots=True)
class GitTree:
    """The files below one path of one commit."""

    commit: str
    files: dict[str, bytes]
    skipped: tuple[str, ...] = ()


def check_ref(ref: str) -> str:
    """Check a branch, tag or commit name."""
    if not isinstance(ref, str) or not _REF.fullmatch(ref) or ".." in ref:
        msg = (
            "the Git ref uses letters, digits, '.', '_', '-' and '/', starts "
            "with a letter or digit and has no '..'"
        )
        raise FetchError(msg, "invalid_ref")
    return ref


def check_repo_path(path: str) -> str:
    """Check the folder of the skill in the repository. Empty: the root."""
    path = path.strip("/")
    if not path:
        return ""
    parts = path.split("/")
    if len(path) > 300 or any(  # noqa: PLR2004
        p in {"", ".", ".."} or not re.fullmatch(r"[A-Za-z0-9_.\-]+", p) for p in parts
    ):
        msg = (
            "the path uses letters, digits, '_', '-', '.' and '/', with no "
            "empty, '.' or '..' parts"
        )
        raise FetchError(msg, "invalid_path")
    return path


class GitFetcher:
    """Fetch one folder of one commit with the git command.

    ``work_dir`` is the parent of the temporary clone folders. ``None``
    uses the system temporary folder.
    """

    def __init__(  # noqa: PLR0913
        self,
        *,
        work_dir: Path | None = None,
        max_repo_bytes: int = MAX_REPO_BYTES,
        timeout: float = GIT_SECONDS,
        max_files: int = 500,
        max_file_bytes: int = 256 * 1024,
        max_read_bytes: int = MAX_READ_BYTES,
        allow_private: bool = False,
        allow_file: bool = False,
        git: str = "git",
    ) -> None:
        self.work_dir = work_dir
        self._max_repo_bytes = max_repo_bytes
        self._timeout = timeout
        self._max_files = max_files
        self._max_file_bytes = max_file_bytes
        self._max_read_bytes = max_read_bytes
        self._allow_private = allow_private
        self._allow_file = allow_file
        self._git = git

    def available(self) -> bool:
        """True if the git command exists."""
        return shutil.which(self._git) is not None

    def environment(self, home: str) -> dict[str, str]:
        """The environment of each git command: no inherited settings."""
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": home,
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "/bin/false",
            "SSH_ASKPASS": "/bin/false",
            "GIT_PROTOCOL_FROM_USER": "0",
        }

    def fetch_command(
        self, checked: CheckedUrl, ref: str, pinned: Sequence[str] | None
    ) -> list[str]:
        """The arguments of ``git fetch``.

        ``pinned`` holds the checked addresses, IPv4 first. libcurl takes
        each of them for the host and tries them in turn, so a host
        without an IPv6 route still works, and no other address is used.
        """
        allow = "file" if checked.scheme == "file" else "https"
        options = [
            "protocol.allow=never",
            f"protocol.{allow}.allow=always",
            "http.followRedirects=false",
            "core.hooksPath=" + os.devnull,
            "credential.helper=",
            "submodule.recurse=false",
            "fetch.recurseSubmodules=false",
            "http.lowSpeedLimit=1000",
            "http.lowSpeedTime=20",
        ]
        if pinned:
            addresses = ",".join(f"[{a}]" if ":" in a else a for a in pinned)
            options.append(
                f"http.curloptResolve={checked.host}:{checked.port}:{addresses}"
            )
        command = [self._git]
        for option in options:
            command += ["-c", option]
        return [
            *command,
            "fetch",
            "--depth=1",
            "--no-tags",
            "--no-recurse-submodules",
            "--quiet",
            "--end-of-options",
            checked.url,
            ref,
        ]

    async def fetch(self, url: str, ref: str, path: str) -> GitTree:
        """Fetch the files below ``path`` at ``ref``."""
        schemes = ("https", "file") if self._allow_file else ("https",)
        checked = check_url(url, schemes=schemes, allow_private=self._allow_private)
        ref = check_ref(ref)
        path = check_repo_path(path)
        # ``which`` reads the folders of PATH: a thread, not the loop.
        if not await asyncio.to_thread(self.available):
            msg = "the git command is not installed"
            raise FetchError(msg, "git_missing")
        pinned: list[str] | None = None
        if checked.scheme == "https":
            if _ip_literal(checked.host):
                pinned = [checked.host.strip("[]")]
            else:
                found = await resolve_public(
                    checked.host, checked.port, allow_private=self._allow_private
                )
                pinned = pin_order(found)
        # The clone folder is made and removed in a thread, not on the loop
        # (TASK-220): the removal deletes each file of the clone.
        # A cancel waits until the thread ends (``run_to_end``), so the holder
        # is never lost and the folder is always removed.
        holder = await run_to_end(self._clone_folder)
        try:
            return await self._fetch_into(holder.name, checked, ref, path, pinned)
        finally:
            await run_to_end(holder.cleanup)

    def _clone_folder(self) -> tempfile.TemporaryDirectory[str]:
        """A new temporary folder for one clone, in ``work_dir``."""
        if self.work_dir is not None:
            self.work_dir.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(prefix="skill-git-", dir=self.work_dir)

    async def _fetch_into(
        self,
        tmp: str,
        checked: CheckedUrl,
        ref: str,
        path: str,
        pinned: list[str] | None,
    ) -> GitTree:
        """Clone into ``tmp`` and read the files below ``path``."""
        repo = Path(tmp) / "repo"
        env = self.environment(tmp)
        await self._run([self._git, "init", "--quiet", str(repo)], env, repo=None)
        await self._run(
            self.fetch_command(checked, ref, pinned), env, repo=repo, watch=True
        )
        # The walk reads each file of the clone: a thread, not the loop.
        if await asyncio.to_thread(_folder_size, repo) > self._max_repo_bytes:
            msg = f"the repository data is larger than {self._max_repo_bytes} bytes"
            raise FetchError(msg, "too_large")
        commit = (
            await self._run(
                [self._git, "rev-parse", "--verify", "FETCH_HEAD^{commit}"],
                env,
                repo=repo,
            )
        ).strip()
        entries, skipped = await self._entries(env, repo, path)
        files: dict[str, bytes] = {}
        total = 0
        for entry in entries:
            total += entry.size
            if total > self._max_read_bytes:
                raise _too_much_read(self._max_read_bytes)
            content = await self._blob(env, repo, entry.blob)
            total += len(content) - entry.size
            if total > self._max_read_bytes:
                raise _too_much_read(self._max_read_bytes)
            files[entry.path] = content
        return GitTree(commit, files, tuple(skipped))

    async def _entries(
        self, env: dict[str, str], repo: Path, path: str
    ) -> tuple[list[GitEntry], list[str]]:
        command = [self._git, "ls-tree", "-r", "-l", "-z", "FETCH_HEAD"]
        if path:
            command += ["--", path + "/"]
        listing = await self._run(command, env, repo=repo)
        entries: list[GitEntry] = []
        skipped: list[str] = []
        prefix = path + "/" if path else ""
        for record in filter(None, listing.split("\0")):
            meta, _, name = record.partition("\t")
            mode, kind, blob, size = meta.split()
            relative = name[len(prefix) :] if name.startswith(prefix) else name
            if kind != "blob" or mode == "120000" or size == "-":
                skipped.append(relative)
                continue
            if int(size) > self._max_file_bytes:
                skipped.append(relative)
                continue
            entries.append(GitEntry(relative, blob, mode, int(size)))
        if len(entries) + len(skipped) > self._max_files:
            msg = f"the folder has more than {self._max_files} files"
            raise FetchError(msg, "too_large")
        return entries, skipped

    async def _blob(self, env: dict[str, str], repo: Path, blob: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{40,64}", blob):
            msg = f"unexpected blob ID {blob!r}"
            raise FetchError(msg)
        return await self._run_bytes(
            [self._git, "cat-file", "blob", blob], env, repo=repo
        )

    async def _run(
        self,
        command: list[str],
        env: dict[str, str],
        *,
        repo: Path | None,
        watch: bool = False,
    ) -> str:
        data = await self._run_bytes(command, env, repo=repo, watch=watch)
        return data.decode("utf-8", errors="replace")

    async def _run_bytes(
        self,
        command: list[str],
        env: dict[str, str],
        *,
        repo: Path | None,
        watch: bool = False,
    ) -> bytes:
        if repo is not None:
            command = [command[0], "-C", str(repo), *command[1:]]
        process = await asyncio.create_subprocess_exec(
            *command,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        watcher = (
            asyncio.create_task(self._watch(process, repo))
            if watch and repo is not None
            else None
        )
        try:
            async with asyncio.timeout(self._timeout):
                out, err = await process.communicate()
        except TimeoutError as exc:
            _kill(process)
            msg = f"git took longer than {self._timeout:.0f} seconds"
            raise FetchError(msg, "timeout") from exc
        finally:
            if watcher is not None:
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher
        if getattr(process, "hagent_too_large", False):
            msg = f"the repository data is larger than {self._max_repo_bytes} bytes"
            raise FetchError(msg, "too_large")
        if process.returncode != 0:
            text = err.decode("utf-8", errors="replace").strip()[:_GIT_OUTPUT_MAX]
            msg = f"git failed: {text or 'exit code ' + str(process.returncode)}"
            raise FetchError(msg, "git_failed")
        return out

    async def _watch(self, process: Any, repo: Path) -> None:
        """Stop git when the clone folder grows past the byte limit."""
        while process.returncode is None:
            await asyncio.sleep(0.25)
            if await asyncio.to_thread(_folder_size, repo) > self._max_repo_bytes:
                process.hagent_too_large = True
                _kill(process)
                return


def pin_order(found: Sequence[tuple[int, str]]) -> list[str]:
    """The checked addresses for the Git pin, IPv4 first."""
    v4 = [a for family, a in found if family == socket.AF_INET]
    v6 = [a for family, a in found if family != socket.AF_INET]
    return v4 + v6


def _too_much_read(limit: int) -> FetchError:
    return FetchError(f"the skill files hold more than {limit} bytes", "too_large")


def _kill(process: Any) -> None:
    with contextlib.suppress(ProcessLookupError):
        process.kill()


def _folder_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size  # noqa: PTH118
    return total
