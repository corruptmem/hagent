"""Find and read skills in public GitHub repositories (TASK-230).

The operator searches or pastes a GitHub URL. This module answers with the
skills of the repositories and reads the files of one skill. Design section
13.7 gives the rules. Terms:

- **Commit**: the 40-digit ID of one state of a repository. The content of
  a commit never changes.
- **Tree**: the list of all files of a commit, with the mode, the size and
  the blob ID of each file.
- **Blob ID**: the SHA-1 hash that Git gives to the content of a file.
- **Rate limit**: GitHub answers a caller with no token only a few times:
  10 searches each minute and 60 other API calls each hour.

The rules:

- A request goes only to ``api.github.com`` and
  ``raw.githubusercontent.com``, also after a redirect. The app never
  fetches the URL that the operator pastes: it reads the owner, the
  repository, the ref and the folder from it and builds its own URL.
- A request has no token, no cookie and no data of the install. The search
  sends the search words only.
- The module reads single files. It unpacks no archive, starts no process
  and writes no file.
- The tree gives the mode and the size of each file before a download. The
  module skips a symbolic link, a submodule, an unsafe path and a large
  file. It compares each download with the blob ID of the tree.
- The answers stay in memory for some time. After a rate limit, the module
  sends no request of that kind until GitHub allows it again.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import posixpath
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Coroutine, Hashable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode, urlsplit
from weakref import WeakValueDictionary

from hagent_app.skills.fetch import (
    FetchError,
    HttpFetcher,
    HttpStatusError,
    check_ref,
    check_repo_path,
)
from hagent_app.skills.format import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_PATH,
    MAX_SKILL_MD_BYTES,
    MAX_TOTAL_BYTES,
    SKILL_FILE,
    SkillFormatError,
    check_path,
    parse_skill,
)

_LOG = logging.getLogger(__name__)

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
WEB = "https://github.com"
HOSTS = frozenset({"api.github.com:443", "raw.githubusercontent.com:443"})
# The topic that the repositories with skills in the Agent Skills format set.
TOPIC = "agent-skills"
# The ref of the default branch.
DEFAULT_REF = "HEAD"

# The most files of one skill folder that the app looks at, also the ones
# that it skips. The limits of the skill format apply to the other ones.
MAX_FOLDER_FILES = 200
# The most repositories that one search reads: the ones that match the
# words, and the ones with the most stars.
MATCHED_REPOSITORIES = 3
TOP_REPOSITORIES = 5
MAX_RESULTS = 12
# A repository that matches the words and has at most this many skills
# shows all of them.
SMALL_REPOSITORY = 5
MAX_SKILLS = 1000
MAX_WORDS = 6
PARALLEL = 6
# One slow repository must not hold the downloads of the other ones.
REPOSITORY_PARALLEL = 3
REQUEST_SECONDS = 15.0
# The time of one search or of one pasted place. The search for the
# repositories gets at most half of it.
SEARCH_SECONDS = 20.0
# The time to read one skill with all its files.
LOAD_SECONDS = 45.0

SEARCH_TTL = 3600.0
# A new commit of a branch shows after this time.
COMMIT_TTL = 60.0
# GitHub resets a limit at least once an hour.
MAX_WAIT = 3600.0

_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_MIN_COMMIT = 4
_WORD = re.compile(r"[a-z0-9]+")
_PLAIN_MODES = frozenset({"100644", "100755"})
# A shorter search sends no request to GitHub.
MIN_WORD = 3
# No compression, so that the byte limit of a download is exact.
_IDENTITY = {"Accept-Encoding": "identity"}
# Files that are never text. The app keeps text only, so it does not
# download them.
_BINARY = frozenset(
    (  # noqa: SIM905 - one line for each item is too long
        ".7z .bin .bmp .docx .eot .exe .gif .gz .ico .jpeg .jpg .mov .mp3 .mp4 "
        ".otf .pdf .png .pptx .tar .tgz .ttf .wav .webm .webp .woff .woff2 .xlsx .zip"
    ).split()
)


class RateLimitError(FetchError):
    """GitHub answers no more requests until ``retry_at`` (Unix time)."""

    def __init__(self, retry_at: float) -> None:
        super().__init__(
            "GitHub limits the number of requests without an account", "rate_limited"
        )
        self.retry_at = retry_at


@dataclass(frozen=True, slots=True)
class Repository:
    """One repository: its owner and its name."""

    owner: str
    name: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def url(self) -> str:
        """The address of the repository, as the skill source keeps it."""
        return f"{WEB}/{self.full_name}"


@dataclass(frozen=True, slots=True)
class GitHubSource:
    """A place in a repository: a ref and a folder."""

    repository: Repository
    ref: str = DEFAULT_REF
    path: str = ""


@dataclass(frozen=True, slots=True)
class FoundSkill:
    """A skill in a repository. ``ref`` is the ref that the search used."""

    name: str
    description: str
    repository: Repository
    ref: str
    path: str


@dataclass(frozen=True, slots=True)
class SearchAnswer:
    """The skills of a search, and the error that cut it short. ``total``
    is the number of skills at the place, also the ones not in ``found``."""

    found: tuple[FoundSkill, ...]
    error: FetchError | None = None
    total: int = 0


@dataclass(frozen=True, slots=True)
class SkillFiles:
    """The files of one skill at one commit, by path below its folder."""

    commit: str
    files: dict[str, bytes]
    skipped: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _File:
    path: str
    mode: str
    blob: str
    size: int


@dataclass(frozen=True, slots=True)
class _Tree:
    files: tuple[_File, ...]
    truncated: bool


@dataclass(slots=True)
class _Findings:
    """The skills that a search found so far, each with its place in the
    list. A search that runs out of time answers with them."""

    skills: dict[tuple[int, ...], FoundSkill] = field(default_factory=dict)
    error: FetchError | None = None

    def in_order(self) -> list[FoundSkill]:
        return [self.skills[key] for key in sorted(self.skills)]


def repository_of(owner: str, name: str) -> Repository:
    """Check the owner and the name of a repository."""
    name = name.removesuffix(".git")
    if not _OWNER.fullmatch(owner) or not _NAME.fullmatch(name) or name in {".", ".."}:
        msg = "the GitHub URL names no repository: use github.com/<owner>/<repository>"
        raise FetchError(msg, "invalid_url")
    return Repository(owner, name)


def parse_source(text: str) -> GitHubSource | None:
    """The place that a pasted GitHub URL names, or ``None`` for text that is
    not a URL (search words). A URL of another site fails.

    These forms work, with and without ``https://``:
    ``github.com/<owner>/<repository>``, the same with ``/tree/<ref>/<folder>``,
    ``/blob/<ref>/<folder>/SKILL.md`` or ``/raw/<ref>/<folder>/SKILL.md``, and
    ``raw.githubusercontent.com/<owner>/<repository>/<ref>/<folder>/SKILL.md``.
    ``<ref>`` is a name, or ``refs/heads/<name>`` or ``refs/tags/<name>`` as
    the "Raw" button of GitHub gives it. The name is one part, so a branch
    with a ``/`` in its name does not work.
    """
    text = text.strip()
    bare = re.match(
        r"^(?:www\.)?(?:github\.com|raw\.githubusercontent\.com)(?:/|$)", text, re.I
    )
    if bare:
        text = "https://" + text
    if "://" not in text:
        return None
    try:
        parts = urlsplit(text)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError as err:
        msg = f"not a valid URL: {err}"
        raise FetchError(msg, "invalid_url") from err
    host = host.removeprefix("www.")
    if (
        parts.scheme.lower() not in {"https", "http"}
        or host not in {"github.com", "raw.githubusercontent.com"}
        or parts.username is not None
        or parts.password is not None
        or port not in {None, 443}
    ):
        msg = "only a URL of a public GitHub repository works here"
        raise FetchError(msg, "invalid_url")
    segments = [s for s in parts.path.split("/") if s]
    owner, name = [*segments, "", ""][:2]
    repository = repository_of(owner, name)
    rest = segments[2:]
    if host == "github.com" and rest:
        if rest[0] not in {"tree", "blob", "raw"} or len(rest) == 1:
            raise _no_folder()
        rest = rest[1:]
    if not rest:
        return GitHubSource(repository)
    if rest[0] == "refs":
        if len(rest) < 3 or rest[1] not in {"heads", "tags"}:  # noqa: PLR2004
            raise _no_folder()
        rest = rest[2:]
    ref, folder = check_ref(rest[0]), rest[1:]
    if folder and folder[-1] == SKILL_FILE:
        folder = folder[:-1]
    return GitHubSource(repository, ref, check_repo_path("/".join(folder)))


def _no_folder() -> FetchError:
    msg = "the GitHub URL names no folder: open the folder of the skill"
    return FetchError(msg, "invalid_url")


def repository_of_url(url: str | None) -> Repository | None:
    """The repository of a stored source URL, or ``None`` for a source that
    is not on GitHub."""
    if not url:
        return None
    try:
        source = parse_source(url)
    except FetchError:
        return None
    return None if source is None else source.repository


def check_commit(commit: str) -> str:
    """Check a full commit ID."""
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        msg = "the commit must be a full commit ID of 40 digits"
        raise FetchError(msg, "invalid_ref")
    return commit


def names_commit(ref: str, commit: str) -> bool:
    """True when ``ref`` is the ID of ``commit``, whole or cut, and not a
    branch or a tag. GitHub shows a commit of a fork under the address of the
    first repository too, so such a ref does not prove the owner."""
    return len(ref) >= _MIN_COMMIT and commit.startswith(ref.lower())


def words_of(query: str) -> tuple[str, ...]:
    """The search words: letters and digits only, so that no text of the
    operator is a search qualifier of GitHub."""
    return tuple(dict.fromkeys(_WORD.findall(query.lower())))[:MAX_WORDS]


def matches(words: Sequence[str], text: str) -> bool:
    """True when ``text`` holds each word."""
    lower = text.lower()
    return all(w in lower for w in words)


class _Cache[T]:
    """Values by key for a time, at most ``size`` of them."""

    def __init__(
        self, size: int, clock: Callable[[], float], ttl: float | None = None
    ) -> None:
        self._size = size
        self._ttl = ttl
        self._clock = clock
        self._items: OrderedDict[Hashable, tuple[float, T]] = OrderedDict()

    def get(self, key: Hashable) -> T | None:
        item = self._items.get(key)
        if item is None:
            return None
        if self._ttl is not None and self._clock() - item[0] >= self._ttl:
            del self._items[key]
            return None
        self._items.move_to_end(key)
        return item[1]

    def put(self, key: Hashable, value: T) -> T:
        self._items[key] = (self._clock(), value)
        self._items.move_to_end(key)
        while len(self._items) > self._size:
            self._items.popitem(last=False)
        return value


def _bad_answer() -> FetchError:
    return FetchError("GitHub sent an answer that the app cannot read")


def _parse(data: bytes) -> Any:
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as err:
        raise _bad_answer() from err


def _parse_tree(data: bytes) -> _Tree:
    answer = _parse(data)
    entries = answer.get("tree") if isinstance(answer, dict) else None
    if not isinstance(entries, list):
        raise _bad_answer()
    files: list[_File] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("type") == "tree":
            continue
        path, size = entry.get("path"), entry.get("size")
        if not isinstance(path, str):
            continue
        files.append(
            _File(
                path,
                str(entry.get("mode")),
                str(entry.get("sha")),
                # A submodule has no size. ``_is_plain`` refuses it.
                size if isinstance(size, int) and size >= 0 else -1,
            )
        )
    return _Tree(tuple(files), bool(answer.get("truncated")))


def _is_plain(file: _File) -> bool:
    """True for a regular file with a safe path and an allowed size. A
    symbolic link has the mode 120000 and a submodule 160000."""
    parts = file.path.split("/")
    return (
        file.mode in _PLAIN_MODES
        and bool(_COMMIT.fullmatch(file.blob))
        and 0 <= file.size <= MAX_FILE_BYTES
        and not {"", ".", ".."} & set(parts)
        and "\\" not in file.path
        and posixpath.splitext(file.path)[1].lower() not in _BINARY
    )


def _blob_id(data: bytes) -> str:
    digest = hashlib.sha1(usedforsecurity=False)
    digest.update(b"blob %d\0" % len(data))
    digest.update(data)
    return digest.hexdigest()


def _reset_time(headers: dict[str, str], now: float) -> float:
    """The time of the next allowed request, at most ``MAX_WAIT`` away."""

    def number(name: str) -> float | None:
        try:
            value = float(headers.get(name, ""))
        except ValueError:
            return None
        return value if value == value else None  # noqa: PLR0124 - not NaN

    after, reset = number("retry-after"), number("x-ratelimit-reset")
    wait = after if after is not None else (reset - now if reset is not None else 60.0)
    return now + min(max(wait, 1.0), MAX_WAIT)


class GitHubClient:
    """Reads public repositories of GitHub with no account.

    Tests pass a fetcher and the addresses of a fake GitHub. No API path
    can set them.
    """

    def __init__(  # noqa: PLR0913 - the tests set the last five
        self,
        http: HttpFetcher | None = None,
        *,
        api: str = API,
        raw: str = RAW,
        clock: Callable[[], float] = time.time,
        search_seconds: float = SEARCH_SECONDS,
        load_seconds: float = LOAD_SECONDS,
    ) -> None:
        self._http = http or HttpFetcher(timeout=REQUEST_SECONDS, hosts=HOSTS)
        self._api = api
        self._raw = raw
        self._clock = clock
        self._search_seconds = search_seconds
        self.load_seconds = load_seconds
        self._blocked: dict[str, float] = {}
        # One request at a time for one answer: a second search then finds
        # the answer of the first one in the cache. A wait for one answer
        # does not stop the other ones.
        self._locks: WeakValueDictionary[Hashable, asyncio.Lock] = WeakValueDictionary()
        self._repositories: _Cache[tuple[Repository, ...]] = _Cache(
            100, clock, SEARCH_TTL
        )
        self._folders: _Cache[tuple[str, ...]] = _Cache(100, clock, SEARCH_TTL)
        self._commits: _Cache[str] = _Cache(200, clock, COMMIT_TTL)
        # The tree of a commit never changes. A tree can be large.
        self._trees: _Cache[_Tree] = _Cache(4, clock)
        self._heads: _Cache[tuple[str, str] | None] = _Cache(500, clock, SEARCH_TTL)
        self._skills: _Cache[SkillFiles] = _Cache(8, clock)

    # ---------------------------------------------------------- requests

    async def _call(self, path: str, *, accept: str) -> bytes:
        """One call of the GitHub API."""
        kind = "search" if path.startswith("/search/") else "core"
        blocked = self._blocked.get(kind, 0.0)
        if self._clock() < blocked:
            raise RateLimitError(blocked)
        try:
            answer = await self._http.get(
                self._api + path, headers={"Accept": accept, **_IDENTITY}
            )
        except HttpStatusError as err:
            limited = err.status == 429 or (  # noqa: PLR2004
                err.status == 403  # noqa: PLR2004
                and (
                    err.headers.get("x-ratelimit-remaining") == "0"
                    or "retry-after" in err.headers
                )
            )
            if limited:
                until = _reset_time(err.headers, self._clock())
                self._blocked[kind] = until
                raise RateLimitError(until) from err
            if err.status in {404, 409, 422}:
                msg = (
                    "GitHub has no such public repository, branch, tag or commit. "
                    "A branch with a / in its name does not work in a URL"
                )
                raise FetchError(msg, "source_not_found") from err
            raise
        return answer.data

    async def _json(self, path: str) -> Any:
        return _parse(await self._call(path, accept="application/vnd.github+json"))

    async def commit(self, repository: Repository, ref: str) -> str:
        """The commit that ``ref`` names now."""
        ref = check_ref(ref)
        if _COMMIT.fullmatch(ref):
            return ref
        key = (repository, ref)
        known = self._commits.get(key)
        if known is not None:
            return known
        data = await self._call(
            f"/repos/{repository.full_name}/commits/{quote(ref, safe='')}",
            accept="application/vnd.github.sha",
        )
        commit = data.decode("ascii", errors="replace").strip()
        if not _COMMIT.fullmatch(commit):
            raise _bad_answer()
        return self._commits.put(key, commit)

    async def _load_tree(self, repository: Repository, ref: str) -> _Tree:
        data = await self._call(
            f"/repos/{repository.full_name}/git/trees/{quote(ref, safe='')}"
            "?recursive=1",
            accept="application/vnd.github+json",
        )
        # A tree has up to some MiB of JSON: a thread, not the loop.
        return await asyncio.to_thread(_parse_tree, data)

    async def _tree(self, repository: Repository, commit: str) -> _Tree:
        """The tree of a commit."""
        key = (repository, commit)
        known = self._trees.get(key)
        if known is not None:
            return known
        return self._trees.put(key, await self._load_tree(repository, commit))

    async def _file(
        self, repository: Repository, ref: str, path: str, entry: _File | None = None
    ) -> bytes:
        """One file. ``entry`` is the file in the tree: the content must have
        its size and its blob ID."""
        url = f"{self._raw}/{repository.full_name}/{quote(ref)}/{quote(path)}"
        limit = MAX_SKILL_MD_BYTES if entry is None else entry.size
        try:
            answer = await self._http.get(url, headers=_IDENTITY, max_bytes=limit)
            data = answer.data
        except HttpStatusError as err:
            if err.status == 429:  # noqa: PLR2004
                raise RateLimitError(_reset_time(err.headers, self._clock())) from err
            raise
        except FetchError as err:
            if entry is not None and err.code == "too_large":
                raise _other_content(path) from err
            raise
        if entry is not None and _blob_id(data) != entry.blob:
            raise _other_content(path)
        return data

    # ------------------------------------------------------------- search

    def _lock(self, *key: Hashable) -> asyncio.Lock:
        """The lock of one answer. It lives while a search uses it."""
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    async def _find_repositories(
        self, words: tuple[str, ...], count: int
    ) -> tuple[Repository, ...]:
        """The repositories with the topic, for the words or by stars."""
        async with self._lock("words", words):
            return await self._ask_repositories(words, count)

    async def _ask_repositories(
        self, words: tuple[str, ...], count: int
    ) -> tuple[Repository, ...]:
        known = self._repositories.get(words)
        if known is not None:
            return known
        query = {
            "q": " ".join([*words, f"topic:{TOPIC}"]),
            "per_page": str(count),
        }
        if not words:
            query["sort"] = "stars"
        answer = await self._json("/search/repositories?" + urlencode(query))
        items = answer.get("items") if isinstance(answer, dict) else None
        if not isinstance(items, list):
            raise _bad_answer()
        found: list[Repository] = []
        for item in items[:count]:
            full = item.get("full_name") if isinstance(item, dict) else None
            if isinstance(full, str) and full.count("/") == 1:
                try:
                    found.append(repository_of(*full.split("/")))
                except FetchError:
                    continue
        return self._repositories.put(words, tuple(found))

    async def _skill_folders(self, repository: Repository) -> tuple[str, ...]:
        """The folders with a ``SKILL.md`` on the default branch."""
        async with self._lock("folders", repository):
            known = self._folders.get(repository)
            if known is not None:
                return known
            tree = await self._load_tree(repository, DEFAULT_REF)
            return self._folders.put(repository, _folders(tree))

    async def _describe(
        self, repository: Repository, ref: str, folder: str
    ) -> FoundSkill | None:
        """Read the name and the description of a skill. ``None`` for a
        ``SKILL.md`` that the app cannot install."""
        key = (repository, ref, folder)
        head = self._heads.get(key)
        if head is None:
            path = posixpath.join(folder, SKILL_FILE)
            try:
                data = await self._file(repository, ref, path)
                doc = parse_skill(data.decode("utf-8"))
            except RateLimitError:
                raise
            except (FetchError, SkillFormatError, UnicodeDecodeError) as err:
                if isinstance(err, FetchError) and err.code == "timeout":
                    raise
                _LOG.info("no skill in %s of %s: %s", folder, repository.full_name, err)
                return None
            head = (doc.name, doc.description)
            self._heads.put(key, head)
        return FoundSkill(head[0], head[1], repository, ref, folder)

    async def _describe_all(
        self,
        places: Sequence[tuple[tuple[int, ...], str]],
        repository: Repository,
        ref: str,
        out: _Findings,
    ) -> None:
        """Read the skills in the folders ``places`` of one repository. Each
        skill goes to ``out`` as soon as it is there."""
        gate = asyncio.Semaphore(REPOSITORY_PARALLEL)

        async def one(key: tuple[int, ...], folder: str) -> None:
            async with gate:
                skill = await self._describe(repository, ref, folder)
            if skill is not None:
                out.skills[key] = skill

        await _each([one(*place) for place in places], out)

    async def search(self, query: str) -> SearchAnswer:
        """The skills that match the words. An error of GitHub does not
        raise: the answer has the skills that the search found before it. A
        slow or a broken repository costs only its own skills."""
        words = words_of(query)
        if not words or max(map(len, words)) < MIN_WORD:
            return SearchAnswer(())
        out = _Findings()
        async with _limit(self._search_seconds, out):
            await self._search(words, out)
        # A repository can hold one skill in more than one folder.
        first: dict[tuple[Repository, str], FoundSkill] = {}
        for skill in out.in_order():
            first.setdefault((skill.repository, skill.name), skill)
        skills = tuple(first.values())[:MAX_RESULTS]
        return SearchAnswer(skills, out.error, len(skills))

    async def _search(self, words: tuple[str, ...], out: _Findings) -> None:
        # First the repositories that match the words, then the ones with
        # the most stars.
        lists: dict[bool, tuple[Repository, ...]] = {}

        async def ask(terms: tuple[str, ...], count: int) -> None:
            lists[bool(terms)] = await self._find_repositories(terms, count)

        async with _limit(self._search_seconds / 2, out):
            await _each(
                [ask(words, MATCHED_REPOSITORIES), ask((), TOP_REPOSITORIES)], out
            )
        matched = lists.get(True, ())
        others = [r for r in lists.get(False, ()) if r not in matched]

        async def read(index: int, repository: Repository) -> None:
            folders = await self._skill_folders(repository)
            hits = [f for f in folders if matches(words, posixpath.basename(f))]
            # The skills with each word in the folder come first, then the
            # other skills of a small repository that matches the words.
            group = 0
            if not hits and repository in matched and len(folders) <= SMALL_REPOSITORY:
                group, hits = 1, list(folders)
            places = [((group, index, n), f) for n, f in enumerate(hits[:MAX_RESULTS])]
            await self._describe_all(places, repository, DEFAULT_REF, out)

        await _each(
            [read(i, r) for i, r in enumerate((*matched, *others))], out, quiet=True
        )

    async def list_source(self, source: GitHubSource) -> SearchAnswer:
        """The skills at a place that the operator pasted. Raise
        ``FetchError`` when there is none."""
        out = _Findings()
        chosen: list[str] = []
        async with _limit(self._search_seconds, out):
            commit = await self.commit(source.repository, source.ref)
            tree = await self._tree(source.repository, commit)
            _check_whole(tree)
            chosen = _chosen(_folders(tree), source.path)
            await self._describe_all(
                [((n,), f) for n, f in enumerate(chosen[: MAX_RESULTS * 2])],
                source.repository,
                commit,
                out,
            )
        found = tuple(
            FoundSkill(s.name, s.description, s.repository, source.ref, s.path)
            for s in out.in_order()
        )
        if not found and out.error is None:
            msg = f"the app cannot read a {SKILL_FILE} file at this place"
            raise FetchError(msg, "no_skill")
        return SearchAnswer(found, out.error, len(chosen))

    # --------------------------------------------------------------- load

    async def load(self, repository: Repository, commit: str, path: str) -> SkillFiles:
        """The files of the skill in the folder ``path`` at ``commit``. Each
        limit applies before the first download."""
        commit, path = check_commit(commit), check_repo_path(path)
        key = (repository, commit, path)
        known = self._skills.get(key)
        if known is not None:
            return known
        tree = await self._tree(repository, commit)
        _check_whole(tree)
        plain, skipped = _skill_entries(tree, path)
        gate = asyncio.Semaphore(PARALLEL)
        prefix = path + "/" if path else ""

        async def one(file: _File) -> tuple[str, bytes]:
            async with gate:
                data = await self._file(repository, commit, prefix + file.path, file)
                return file.path, data

        # A failed download stops the other ones.
        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(one(f)) for f in plain]
        except* FetchError as errors:
            raise _first(errors) from None
        files = dict(t.result() for t in tasks)
        return self._skills.put(key, SkillFiles(commit, files, tuple(skipped)))


def _slow() -> FetchError:
    msg = "GitHub did not answer in time, so a part of the skills can be missing"
    return FetchError(msg, "timeout")


def _other_content(path: str) -> FetchError:
    msg = f"the content of {path} is not the content of the commit"
    return FetchError(msg, "content_changed")


@asynccontextmanager
async def _limit(seconds: float, out: _Findings) -> AsyncIterator[None]:
    """Stop the block after ``seconds`` and keep what is in ``out``."""
    try:
        async with asyncio.timeout(seconds):
            yield
    except TimeoutError:
        out.error = out.error or _slow()


async def _each(
    jobs: Sequence[Coroutine[Any, Any, None]], out: _Findings, *, quiet: bool = False
) -> None:
    """Run the jobs at the same time. A job that fails stops no other one.
    ``quiet``: only a rate limit and a slow answer are an error of the
    search; another fault of a repository goes to the log."""
    for result in await asyncio.gather(*jobs, return_exceptions=True):
        if not isinstance(result, BaseException):
            continue
        if isinstance(result, FetchError):
            _LOG.info("a part of a skill search failed: %s", result)
            if not quiet or result.code in {"rate_limited", "timeout"}:
                out.error = out.error or result
        elif isinstance(result, Exception):
            # The text of a stranger must not break the search.
            _LOG.error("a part of a skill search broke", exc_info=result)
        else:
            raise result


def _first(errors: BaseExceptionGroup[FetchError]) -> FetchError:
    for error in errors.exceptions:
        return _first(error) if isinstance(error, BaseExceptionGroup) else error
    return _bad_answer()


def _is_folder(path: str) -> bool:
    """True for a folder that an install accepts."""
    try:
        return check_repo_path(path) == path
    except FetchError:
        return False


def _check_whole(tree: _Tree) -> None:
    """Refuse a file list that GitHub cut: a file of a skill can be missing."""
    if tree.truncated:
        msg = (
            "the repository is too large: GitHub gives only a part of its list "
            "of files, so the app cannot read a skill from it"
        )
        raise FetchError(msg, "too_large")


def _chosen(folders: Sequence[str], path: str) -> list[str]:
    """The skill folders at ``path``. Raise ``FetchError`` for none."""
    if path in folders:
        # The place is the folder of one skill.
        return [path]
    prefix = path + "/" if path else ""
    chosen = [f for f in folders if f.startswith(prefix)]
    if not chosen:
        where = f"the folder {path}" if path else "the repository"
        msg = f"{where} has no {SKILL_FILE} file"
        raise FetchError(msg, "no_skill")
    return chosen


def _is_kept(path: str) -> bool:
    """True for a path that the skill format keeps."""
    try:
        return path == SKILL_FILE or check_path(path) == path
    except SkillFormatError:
        return False


def _folders(tree: _Tree) -> tuple[str, ...]:
    """The folders of the tree that hold a plain ``SKILL.md``."""
    found = [
        posixpath.dirname(f.path)
        for f in tree.files
        if posixpath.basename(f.path) == SKILL_FILE and _is_plain(f)
    ]
    found = [f for f in found if _is_folder(f)]
    return tuple(sorted(found, key=lambda p: (p.count("/"), p))[:MAX_SKILLS])


def _skill_entries(tree: _Tree, path: str) -> tuple[list[_File], list[str]]:
    """The files of the folder ``path`` to download, with paths below the
    folder, and the paths to skip. Raise ``FetchError`` above a limit."""
    prefix = path + "/" if path else ""
    plain: list[_File] = []
    skipped: list[str] = []
    for file in tree.files:
        if not file.path.startswith(prefix):
            continue
        relative = file.path[len(prefix) :]
        if len(plain) + len(skipped) >= MAX_FOLDER_FILES:
            msg = f"the folder of the skill has more than {MAX_FOLDER_FILES} files"
            raise FetchError(msg, "too_large")
        if _is_plain(file) and _is_kept(relative):
            plain.append(_File(relative, file.mode, file.blob, file.size))
        else:
            # A name that is no Unicode text has no JSON form.
            name = relative[:MAX_PATH].encode(errors="replace").decode()
            skipped.append(name)
    if SKILL_FILE not in {f.path for f in plain}:
        msg = f"the folder {path or '/'} has no {SKILL_FILE} file"
        raise FetchError(msg, "no_skill")
    # The limits of the skill format, before the first download.
    main = next(f for f in plain if f.path == SKILL_FILE)
    if main.size > MAX_SKILL_MD_BYTES:
        msg = f"{SKILL_FILE} is larger than {MAX_SKILL_MD_BYTES} bytes"
        raise FetchError(msg, "too_large")
    if len(plain) > MAX_FILES + 1:
        msg = f"a skill has at most {MAX_FILES} extra files"
        raise FetchError(msg, "too_large")
    if sum(f.size for f in plain) > MAX_TOTAL_BYTES:
        msg = f"the skill is larger than {MAX_TOTAL_BYTES} bytes in total"
        raise FetchError(msg, "too_large")
    return plain, skipped
