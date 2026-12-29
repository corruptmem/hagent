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
- ``HttpFetcher`` can take a list of **origins** (scheme, host and port). Only
  for these it permits HTTP and private addresses, also after a redirect. The
  machine option ``image_origins`` sets it for machine images. The default is
  the empty list, and no API path can set it.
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
import functools
import hashlib
import ipaddress
import os
import re
import shutil
import signal
import socket
import tempfile
import time
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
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
# The name prefix of each temporary clone folder.
CLONE_PREFIX = "skill-git-"
# The limits of one git command (review B1 of TASK-210.30). git gets no more
# address space than ``GIT_MEMORY_BYTES``: a delta of a few bytes can ask
# for a blob of many GiB. The app reads at most ``max_output`` bytes of the
# output of a command (``GIT_OUTPUT_BYTES`` by default) and stops git at the
# limit, and it keeps at most ``GIT_STDERR_BYTES`` of the error output.
GIT_MEMORY_BYTES = 1024 * 1024 * 1024
GIT_OUTPUT_BYTES = 64 * 1024
GIT_STDERR_BYTES = 64 * 1024
_READ_CHUNK = 64 * 1024
# The git settings that keep its memory use small: small pack windows and
# two threads for the delta work.
GIT_MEMORY_OPTIONS = (
    "core.packedGitWindowSize=32m",
    "core.packedGitLimit=256m",
    "core.deltaBaseCacheLimit=16m",
    "pack.threads=2",
)
# The texts of git when it gets no more memory.
_NO_MEMORY = (b"Out of memory", b"Cannot allocate memory", b"cannot allocate")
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
    for network in local_networks():
        if ip in network or parsed in network:
            msg = f"the address {address} is in a network of this host ({network})"
            raise FetchError(msg, "address_refused")


type Network = ipaddress.IPv4Network | ipaddress.IPv6Network

# The files of the kernel that name the networks of the interfaces of the
# host: the IPv4 routes without a gateway, and the IPv6 interface addresses
# with their prefix lengths. Tests replace them.
ROUTES_V4 = Path("/proc/net/route")
ADDRESSES_V6 = Path("/proc/net/if_inet6")
_LOCAL_SECONDS = 60.0
_local_cache: tuple[float, tuple[Network, ...]] = (-_LOCAL_SECONDS, ())


def local_networks() -> tuple[Network, ...]:
    """The global networks of the interfaces of this host (review N3 of
    TASK-210.30). A home with global IPv6 addresses has public addresses
    that are not the internet: an image download or a skill import must not reach
    them. The list stays for a minute."""
    global _local_cache  # noqa: PLW0603 - a small cache of the module
    now = time.monotonic()
    if now - _local_cache[0] < _LOCAL_SECONDS:
        return _local_cache[1]
    networks = parse_routes_v4(_read(ROUTES_V4)) + parse_addresses_v6(
        _read(ADDRESSES_V6)
    )
    found = tuple(n for n in dict.fromkeys(networks) if n.is_global)
    _local_cache = (now, found)
    return found


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return ""


def parse_routes_v4(text: str) -> list[Network]:
    """The networks of ``/proc/net/route`` that have no gateway (the
    networks of the interfaces). The default route has mask 0: not one."""
    found: list[Network] = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 8:  # noqa: PLR2004 - the columns of the file
            continue
        try:
            destination, gateway, mask = (
                int(parts[1], 16),
                int(parts[2], 16),
                int(parts[7], 16),
            )
        except ValueError:
            continue
        if gateway or not mask:
            continue
        address = ipaddress.IPv4Address(destination.to_bytes(4, "little"))
        netmask = ipaddress.IPv4Address(mask.to_bytes(4, "little"))
        with contextlib.suppress(ValueError):
            found.append(ipaddress.IPv4Network(f"{address}/{netmask}", strict=False))
    return found


def parse_addresses_v6(text: str) -> list[Network]:
    """The networks of the addresses in ``/proc/net/if_inet6``."""
    found: list[Network] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:  # noqa: PLR2004 - the columns of the file
            continue
        try:
            address = ipaddress.IPv6Address(bytes.fromhex(parts[0]))
            length = int(parts[2], 16)
            found.append(ipaddress.IPv6Network(f"{address}/{length}", strict=False))
        except ValueError:
            continue
    return found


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

    @property
    def origin(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"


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
    if port == 0:
        # Else it would count as a URL with no port.
        msg = "the URL must not name port 0"
        raise FetchError(msg, "invalid_url")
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


def parse_origin(text: str) -> str:
    """The one form ``scheme://host:port`` of an origin: ``http`` or ``https``,
    a host and an optional port, with no path. Raise ``FetchError``."""
    checked = check_url(text, schemes=("http", "https"), allow_private=True)
    parts = urlsplit(checked.url)
    if parts.path not in {"", "/"} or "?" in checked.url or "#" in checked.url:
        msg = "an origin has a scheme, a host and an optional port only"
        raise FetchError(msg, "invalid_url")
    return checked.origin


def check_source(url: str, origins: Collection[str] = ()) -> CheckedUrl:
    """``check_url`` for a fetch with a list of ``origins``. A URL of a listed
    origin can use HTTP and a private address. Each other URL gets the normal
    rule: HTTPS and a public address."""
    if origins:
        with contextlib.suppress(FetchError):
            checked = check_url(url, schemes=("http", "https"), allow_private=True)
            if checked.origin in origins:
                return checked
    return check_url(url)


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
    # Each URL of the fetch: the first one, then each redirect.
    hops: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Saved:
    """A fetch that went to a file: its size, its SHA-256 and the SHA-256 of
    ``prefix`` and the file together."""

    size: int
    sha256: str
    prefixed: str


# A file download with no byte for this time fails.
STALL_SECONDS = 60.0
# With no known length, the check of the free space runs again after this.
_ROOM_STEP = 64 * 1024 * 1024


class HttpFetcher:
    """Fetch one URL with the SSRF checks, a byte limit and a time limit.

    ``hosts`` limits the requests to these ``host:port`` values. ``None``
    allows each public host. ``origins`` are the origins that can use HTTP and
    a private address (``check_source``).
    """

    def __init__(  # noqa: PLR0913 - the options of a fetch
        self,
        *,
        max_bytes: int = MAX_DOWNLOAD_BYTES,
        timeout: float = FETCH_SECONDS,
        allow_private: bool = False,
        schemes: tuple[str, ...] = ("https",),
        hosts: frozenset[str] | None = None,
        origins: Collection[str] = (),
    ) -> None:
        self.max_bytes = max_bytes
        self._origins = frozenset(parse_origin(o) for o in origins)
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
        if self._origins:
            checked = check_source(url, self._origins)
        else:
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
        async with self._open(url, headers) as (hops, response):
            data = await self._read(response, limit)
        return Download(hops[-1], data, hops)

    async def save(
        self, url: str, path: Path, *, prefix: bytes = b"", keep_free: int = 0
    ) -> Saved:
        """Fetch ``url`` into the new file ``path`` with the checks and the
        limits of ``get``. The bytes go to the disk as they come: no more than
        one chunk is in memory. ``keep_free``: fail with ``no_space`` when the
        disk has fewer free bytes than this. The caller removes the file, also
        after an error."""
        try:
            async with (
                asyncio.timeout(self._timeout),
                # The hash is the one of the file on the server.
                self._open(url, {"Accept-Encoding": "identity"}, raw=True) as (
                    _,
                    response,
                ),
            ):
                return await self._save(response, path, prefix, keep_free)
        except TimeoutError as err:
            msg = f"the fetch took longer than {self._timeout:.0f} seconds"
            raise FetchError(msg, "timeout") from err

    async def _save(
        self,
        response: aiohttp.ClientResponse,
        path: Path,
        prefix: bytes,
        keep_free: int,
    ) -> Saved:
        if response.headers.get("Content-Encoding", "identity") != "identity":
            msg = "the server sent the file in another encoding"
            raise FetchError(msg)
        limit = self.max_bytes
        too_large = FetchError(
            f"the download is larger than {limit} bytes", "too_large"
        )
        length = response.content_length
        if length is not None and length > limit:
            raise too_large
        plain = hashlib.sha256()
        both = hashlib.sha256(prefix)

        def room(more: int) -> None:
            if shutil.disk_usage(path.parent).free - more < keep_free:
                msg = "the disk of hagent has too little free space for the file"
                raise FetchError(msg, "no_space")

        await asyncio.to_thread(room, length or 0)
        total = checked = 0
        handle = await run_to_end(lambda: path.open("xb"))

        def write(chunk: bytes) -> None:
            handle.write(chunk)
            plain.update(chunk)
            both.update(chunk)

        try:
            async for chunk in response.content.iter_chunked(1024 * 1024):
                total += len(chunk)
                if total > limit:
                    raise too_large
                if length is None and total - checked >= _ROOM_STEP:
                    checked = total
                    await asyncio.to_thread(room, 0)
                await run_to_end(functools.partial(write, chunk))
        finally:
            await run_to_end(handle.close)
        return Saved(total, plain.hexdigest(), both.hexdigest())

    def _session(
        self, checked: CheckedUrl, timeout: aiohttp.ClientTimeout, *, raw: bool
    ) -> aiohttp.ClientSession:
        """The session of one hop. Each hop has its own one: the permission for a
        private address belongs to the whole origin of the hop. The resolver sees
        only the host and the port, so it cannot tell HTTP from HTTPS."""
        private = self._allow_private or checked.origin in self._origins
        return aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(
                resolver=PublicResolver(allow_private=private),
                use_dns_cache=False,
                force_close=True,
            ),
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=timeout,
            auto_decompress=not raw,
        )

    @contextlib.asynccontextmanager
    async def _open(
        self, url: str, headers: Mapping[str, str], *, raw: bool = False
    ) -> AsyncIterator[tuple[tuple[str, ...], aiohttp.ClientResponse]]:
        """The answer 200 for ``url``, after the checked redirects, and each URL
        on the way. ``raw``: the body as the server sent it, with no limit but
        ``STALL_SECONDS`` for one read; the caller limits the whole time."""
        timeout = (
            aiohttp.ClientTimeout(
                total=None, sock_connect=FETCH_SECONDS, sock_read=STALL_SECONDS
            )
            if raw
            else aiohttp.ClientTimeout(total=self._timeout)
        )
        hops: list[str] = []
        current = url
        try:
            for _ in range(MAX_REDIRECTS + 1):
                checked = self._check(current)
                hops.append(checked.url)
                async with (
                    self._session(checked, timeout, raw=raw) as session,
                    session.get(
                        checked.url,
                        allow_redirects=False,
                        headers={"Accept": "*/*", "User-Agent": USER_AGENT, **headers},
                    ) as response,
                ):
                    if response.status in {301, 302, 303, 307, 308}:
                        location = response.headers.get("Location")
                        if not location:
                            msg = "a redirect has no Location header"
                            raise FetchError(msg)
                        current = urljoin(checked.url, location)
                        continue
                    if response.status != 200:  # noqa: PLR2004
                        raise HttpStatusError(response.status, response.headers)
                    yield tuple(hops), response
                    return
            msg = f"more than {MAX_REDIRECTS} redirects"
            raise FetchError(msg, "too_many_redirects")
        except aiohttp.ClientError as err:
            msg = f"the fetch failed: {err}"
            raise FetchError(msg) from err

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
        memory_bytes: int = GIT_MEMORY_BYTES,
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
        self._memory_bytes = memory_bytes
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
            # Each malloc arena of a thread takes address space: keep two.
            "MALLOC_ARENA_MAX": "2",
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
            *GIT_MEMORY_OPTIONS,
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
        return tempfile.TemporaryDirectory(prefix=CLONE_PREFIX, dir=self.work_dir)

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
        # One record more than the limit is enough to refuse the folder.
        listing = await self._run(
            command,
            env,
            repo=repo,
            max_output=(self._max_files + 1) * 4400,
            max_records=self._max_files + 1,
        )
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
            [self._git, "cat-file", "blob", blob],
            env,
            repo=repo,
            max_output=self._max_file_bytes,
        )

    async def _run(  # noqa: PLR0913
        self,
        command: list[str],
        env: dict[str, str],
        *,
        repo: Path | None,
        watch: bool = False,
        max_output: int = GIT_OUTPUT_BYTES,
        max_records: int | None = None,
    ) -> str:
        data = await self._run_bytes(
            command,
            env,
            repo=repo,
            watch=watch,
            max_output=max_output,
            max_records=max_records,
        )
        return data.decode("utf-8", errors="replace")

    async def spawn(
        self,
        command: list[str],
        env: dict[str, str],
        *,
        stdout: Any = asyncio.subprocess.PIPE,
        stdin: Any = asyncio.subprocess.DEVNULL,
    ) -> asyncio.subprocess.Process:
        """Start one git command with the memory limit of the fetcher."""
        return await asyncio.create_subprocess_exec(
            *limited(command, self._memory_bytes),
            env=env,
            stdin=stdin,
            stdout=stdout,
            stderr=asyncio.subprocess.PIPE,
            # A group of its own: a kill stops the children of git too
            # (index-pack, the remote helper, ssh). A child that lives on
            # would keep the pipes open, and the wait would never end.
            # No ``preexec_fn``: Python code in the child of a process with
            # threads can crash (TASK-210.30, a segfault on the VM). The
            # shell of ``limited`` sets the limit.
            start_new_session=True,
        )

    async def _run_bytes(  # noqa: PLR0913
        self,
        command: list[str],
        env: dict[str, str],
        *,
        repo: Path | None,
        watch: bool = False,
        max_output: int = GIT_OUTPUT_BYTES,
        max_records: int | None = None,
        stdin: Any = asyncio.subprocess.DEVNULL,
    ) -> bytes:
        """Run git and return its output. The output is read as a stream:
        past ``max_output`` bytes, or past ``max_records`` NUL-ended records,
        git stops and the call fails with ``too_large``. Each exit path,
        also a cancel, kills git and waits for it."""
        if repo is not None:
            command = [command[0], "-C", str(repo), *command[1:]]
        process = await self.spawn(command, env, stdin=stdin)
        watcher = (
            asyncio.create_task(self._watch(process, repo))
            if watch and repo is not None
            else None
        )
        assert process.stdout is not None  # noqa: S101 - a pipe
        assert process.stderr is not None  # noqa: S101 - a pipe
        errors = asyncio.create_task(_read_errors(process.stderr))
        out = bytearray()
        records = 0
        try:
            async with asyncio.timeout(self._timeout):
                while chunk := await process.stdout.read(_READ_CHUNK):
                    out += chunk
                    if max_records is not None:
                        records += chunk.count(b"\0")
                    if len(out) > max_output or (
                        max_records is not None and records > max_records
                    ):
                        msg = "the output of git is larger than its limit"
                        raise FetchError(msg, "too_large")
                await process.wait()
                err = await errors
        except TimeoutError as exc:
            msg = f"git took longer than {self._timeout:.0f} seconds"
            raise FetchError(msg, "timeout") from exc
        finally:
            if process.returncode is None:
                _kill(process)
                await asyncio.shield(_end(process))
            errors.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await errors
            if watcher is not None:
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher
        if getattr(process, "hagent_too_large", False):
            msg = f"the repository data is larger than {self._max_repo_bytes} bytes"
            raise FetchError(msg, "too_large")
        if process.returncode != 0:
            if any(text in err for text in _NO_MEMORY):
                msg = (
                    "git needs more memory than its limit of "
                    f"{self._memory_bytes // (1024 * 1024)} MiB"
                )
                raise FetchError(msg, "too_large")
            text = err.decode("utf-8", errors="replace").strip()[:_GIT_OUTPUT_MAX]
            msg = f"git failed: {text or 'exit code ' + str(process.returncode)}"
            raise FetchError(msg, "git_failed")
        return bytes(out)

    async def _watch(self, process: Any, repo: Path) -> None:
        """Stop git when the clone folder grows past the byte limit."""
        while process.returncode is None:
            await asyncio.sleep(0.25)
            if await asyncio.to_thread(_folder_size, repo) > self._max_repo_bytes:
                process.hagent_too_large = True
                _kill(process)
                return


def remove_stale_folders(work_dir: Path) -> int:
    """Remove the clone folders that a killed app left in ``work_dir``
    (review I2 of TASK-210.30): a folder can hold a deploy key. It runs at
    start, before any fetch. Return the number of folders."""
    removed = 0
    with contextlib.suppress(FileNotFoundError):
        for entry in work_dir.iterdir():
            if entry.name.startswith(CLONE_PREFIX) and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
    return removed


def pin_order(found: Sequence[tuple[int, str]]) -> list[str]:
    """The checked addresses for the Git pin, IPv4 first."""
    v4 = [a for family, a in found if family == socket.AF_INET]
    v6 = [a for family, a in found if family != socket.AF_INET]
    return v4 + v6


def _too_much_read(limit: int) -> FetchError:
    return FetchError(f"the skill files hold more than {limit} bytes", "too_large")


async def _end(process: asyncio.subprocess.Process) -> None:
    """Wait for a killed git. The read of its output stopped at a limit, so
    the pipe is paused: read it to its end, else the wait never ends."""
    if process.stdout is not None:
        while await process.stdout.read(_READ_CHUNK):
            pass
    await process.wait()


# The shell line of ``limited``. It is fixed: the limit and the command go
# in as arguments, never into the line.
_LIMIT_SCRIPT = 'ulimit -v "$1" || exit 125; shift; exec "$@"'


def limited(command: list[str], limit: int) -> list[str]:
    """``command`` with an address space limit of ``limit`` bytes. A POSIX
    shell (dash, busybox) sets the limit and then becomes the command, so
    no Python code runs between fork and exec."""
    return ["/bin/sh", "-c", _LIMIT_SCRIPT, "sh", str(limit // 1024), *command]


async def _read_errors(stream: asyncio.StreamReader) -> bytes:
    """The first ``GIT_STDERR_BYTES`` of the error output. The rest is read
    and dropped, so that git never blocks on a full pipe."""
    kept = bytearray()
    while chunk := await stream.read(_READ_CHUNK):
        if len(kept) < GIT_STDERR_BYTES:
            kept += chunk[: GIT_STDERR_BYTES - len(kept)]
    return bytes(kept)


def _kill(process: Any) -> None:
    """Kill git and each process of its group."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        process.kill()


def _folder_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size  # noqa: PTH118
    return total
