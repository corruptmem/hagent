"""A fake GitHub for the tests: the API and the raw files on 127.0.0.1.

It records each request, so a test can check what the app sent. It answers
with the JSON fields that the app reads, in the form of the GitHub REST API.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer
from hagent_app.skills.fetch import HttpFetcher
from hagent_app.skills.github import GitHubClient
from hagent_app.skills.workspace import SharedSkill

FILE = "100644"
SCRIPT = "100755"
SYMLINK = "120000"
SUBMODULE = "160000"


def skill_text(name: str, description: str = "A skill.", body: str = "Steps.") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n{body}\n"


async def one_installed_skill(_names: Sequence[str]) -> list[SharedSkill]:
    """The ``ConversationParts.shared_skills`` of an app with one skill."""
    return [SharedSkill("charts", {"SKILL.md": skill_text("charts")}, trusted=False)]


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324


@dataclass
class Repo:
    """One repository: the files of each commit and the refs."""

    commits: dict[str, dict[str, tuple[str, bytes]]] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)
    topic: bool = True
    stars: int = 0
    truncated: bool = False

    def commit(self, files: dict[str, Any], ref: str = "main") -> str:
        """Add a commit. A value is text, bytes, or (mode, bytes)."""
        tree = {}
        for path, value in files.items():
            mode, data = value if isinstance(value, tuple) else (FILE, value)
            tree[path] = (mode, data.encode() if isinstance(data, str) else data)
        text = repr((len(self.commits), sorted(tree.items())))
        commit = hashlib.sha1(text.encode()).hexdigest()  # noqa: S324
        self.commits[commit] = tree
        self.refs[ref] = commit
        self.refs["HEAD"] = self.refs.get("main", commit)
        return commit


@dataclass
class Seen:
    """One request that the fake got."""

    path: str
    query: dict[str, str]
    headers: dict[str, str]


@dataclass
class FakeGitHub:
    repos: dict[str, Repo] = field(default_factory=dict)
    seen: list[Seen] = field(default_factory=list)
    # The answer of each API call of a kind (``search``, ``core``, ``raw``)
    # in place of the normal one: the status and the headers.
    refuse: dict[str, tuple[int, dict[str, str]]] = field(default_factory=dict)
    # A raw path to other bytes than the commit has.
    changed: dict[str, bytes] = field(default_factory=dict)
    # A path to the target of a redirect.
    redirects: dict[str, str] = field(default_factory=dict)
    # The start of a path that gets its answer after ``slow_seconds``, or not
    # before the end of the test.
    slow: tuple[str, ...] = ()
    slow_seconds: float | None = None
    released: asyncio.Event = field(default_factory=asyncio.Event)
    # A path in a tree to the size that the API gives for it.
    sizes: dict[str, int] = field(default_factory=dict)
    base: str = ""

    def paths(self, start: str = "/") -> list[str]:
        return [s.path for s in self.seen if s.path.startswith(start)]

    async def handle(  # noqa: PLR0911 - one return for each kind of answer
        self, request: web.Request
    ) -> web.Response:
        path = request.path
        self.seen.append(Seen(path, dict(request.query), dict(request.headers)))
        if self.slow and path.startswith(self.slow):
            with suppress(TimeoutError):
                await asyncio.wait_for(self.released.wait(), self.slow_seconds)
        if path in self.redirects:
            return web.Response(status=302, headers={"Location": self.redirects[path]})
        parts = path.strip("/").split("/")
        kind = {"search": "search", "repos": "core"}.get(parts[0], "raw")
        if kind in self.refuse:
            status, headers = self.refuse[kind]
            return web.json_response({"message": "no"}, status=status, headers=headers)
        if kind == "search":
            return self._search(request.query["q"], int(request.query["per_page"]))
        owner, name = parts[1:3] if kind == "core" else parts[:2]
        repo = self.repos.get(f"{owner}/{name}")
        if repo is None:
            return web.json_response({"message": "Not Found"}, status=404)
        if kind == "raw":
            return self._raw(repo, parts[2], "/".join(parts[3:]), path)
        ref = parts[-1]
        commit = ref if ref in repo.commits else repo.refs.get(ref)
        if commit is None:
            return web.json_response({"message": "No commit found"}, status=422)
        if parts[3] == "commits":
            return web.Response(text=commit)
        return web.json_response(
            {
                "sha": commit,
                "truncated": repo.truncated,
                "tree": [
                    self._entry(p, m, d) for p, (m, d) in repo.commits[commit].items()
                ],
            }
        )

    def _entry(self, path: str, mode: str, data: bytes) -> dict[str, Any]:
        if mode == SUBMODULE:
            return {"path": path, "mode": mode, "type": "commit", "sha": "a" * 40}
        return {
            "path": path,
            "mode": mode,
            "type": "blob",
            "sha": blob_id(data),
            "size": self.sizes.get(path, len(data)),
        }

    def _raw(self, repo: Repo, ref: str, file: str, path: str) -> web.Response:
        commit = ref if ref in repo.commits else repo.refs.get(ref, "")
        entry = repo.commits.get(commit, {}).get(file)
        if entry is None:
            return web.Response(status=404, text="404: Not Found")
        return web.Response(body=self.changed.get(path, entry[1]))

    def _search(self, query: str, count: int) -> web.Response:
        words = [w for w in query.split() if ":" not in w]
        found = [
            (repo.stars, name)
            for name, repo in self.repos.items()
            if repo.topic and all(w in name.lower() for w in words)
        ]
        items = [{"full_name": name} for _, name in sorted(found, reverse=True)]
        return web.json_response({"items": items[:count]})

    def client(self, **options: Any) -> GitHubClient:
        """A client that can reach only this fake."""
        hosts = options.pop("hosts", frozenset({self.base.removeprefix("http://")}))
        http = HttpFetcher(allow_private=True, schemes=("http",), hosts=hosts)
        return GitHubClient(http, api=self.base, raw=self.base, **options)


@asynccontextmanager
async def fake_github() -> AsyncIterator[FakeGitHub]:
    fake = FakeGitHub()
    app = web.Application()
    app.router.add_get("/{path:.*}", fake.handle)
    async with TestServer(app, host="127.0.0.1") as server:
        fake.base = f"http://127.0.0.1:{server.port}"
        try:
            yield fake
        finally:
            fake.released.set()
