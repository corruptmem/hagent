"""The GitHub client of the skill finder (TASK-230): the hosts, the limits,
the rate limit and the search. A fake GitHub answers; no test needs the
internet."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from hagent_app.skills import github as github_module
from hagent_app.skills.fetch import FetchError, HttpFetcher
from hagent_app.skills.format import (
    MAX_DEPTH,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_PATH,
    parse_skill,
)
from hagent_app.skills.github import (
    HOSTS,
    MAX_FOLDER_FILES,
    MAX_WAIT,
    GitHubClient,
    GitHubSource,
    RateLimitError,
    Repository,
    names_commit,
    parse_source,
    repository_of_url,
    words_of,
)
from helpers.fake_github import (
    SCRIPT,
    SUBMODULE,
    SYMLINK,
    FakeGitHub,
    Repo,
    fake_github,
    skill_text,
)
from helpers.jump_clock import jump_clock

DEMO = Repository("example", "demo-skills")


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def github() -> AsyncIterator[FakeGitHub]:
    async with fake_github() as fake:
        repo = fake.repos[DEMO.full_name] = Repo(stars=5)
        repo.commit(
            {
                "README.md": "Hi",
                "skills/charts/SKILL.md": skill_text("charts", "Draw charts."),
                "skills/charts/ref/colours.md": "Red.",
                "skills/charts/run.sh": (SCRIPT, b"exit 1\n"),
                "skills/tables/SKILL.md": skill_text("tables", "Draw tables."),
            }
        )
        yield fake


# -------------------------------------------------------------- pasted URLs


@pytest.mark.parametrize(
    ("text", "ref", "path"),
    [
        ("https://github.com/example/demo-skills", "HEAD", ""),
        ("  github.com/example/demo-skills/  ", "HEAD", ""),
        ("https://www.github.com/example/demo-skills.git", "HEAD", ""),
        ("https://github.com/example/demo-skills?tab=readme#top", "HEAD", ""),
        ("https://github.com/example/demo-skills/tree/v1", "v1", ""),
        ("https://github.com/example/demo-skills/tree/v1/a/b", "v1", "a/b"),
        ("https://github.com/example/demo-skills/blob/v1/a/SKILL.md", "v1", "a"),
        (
            "https://raw.githubusercontent.com/example/demo-skills/v1/a/SKILL.md",
            "v1",
            "a",
        ),
        # The link of the "Raw" button of GitHub, and the address it leads to.
        (
            "https://github.com/example/demo-skills/raw/refs/heads/main/a/SKILL.md",
            "main",
            "a",
        ),
        (
            "https://raw.githubusercontent.com/example/demo-skills/refs/heads/main/"
            "a/b/SKILL.md",
            "main",
            "a/b",
        ),
        (
            "https://raw.githubusercontent.com/example/demo-skills/refs/tags/v1/SKILL.md",
            "v1",
            "",
        ),
        ("https://github.com/example/demo-skills/raw/v1/a/SKILL.md", "v1", "a"),
        ("https://github.com/example/demo-skills/tree/refs/heads/v1/a", "v1", "a"),
    ],
)
def test_a_pasted_url_names_a_place(text: str, ref: str, path: str) -> None:
    assert parse_source(text) == GitHubSource(DEMO, ref, path)


@pytest.mark.parametrize("text", ["charts", "draw charts", "a/b", "", "github"])
def test_search_words_are_no_url(text: str) -> None:
    assert parse_source(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "https://example.org/example/demo-skills",
        "https://github.com.example.org/example/demo-skills",
        "https://github.com@example.org/example/demo-skills",
        "https://user:word@github.com/example/demo-skills",
        "https://github.com:8443/example/demo-skills",
        "https://gist.github.com/example/demo-skills",
        "http://127.0.0.1/example/demo-skills",
        "file:///example/demo-skills",
        "https://github.com/example",
        "https://github.com/../demo-skills",
        "https://github.com/example/..",
        "https://github.com/example/demo-skills/issues/1",
        "https://github.com/example/demo-skills/tree",
        "https://github.com/example/demo-skills/raw",
        "https://github.com/example/demo-skills/raw/refs/heads",
        "https://github.com/example/demo-skills/raw/refs/pull/1/merge/SKILL.md",
        "https://github.com/example/demo-skills/tree/--upload-pack/a",
        "https://github.com/example/demo-skills/tree/main/../../other",
        "https://[github.com/example/demo-skills",
    ],
)
def test_another_url_is_refused(text: str) -> None:
    with pytest.raises(FetchError) as err:
        parse_source(text)
    assert err.value.code in {"invalid_url", "invalid_ref", "invalid_path"}
    assert repository_of_url(text) is None


def test_the_search_words_hold_no_qualifier() -> None:
    assert words_of("Charts user:example topic:x&per_page=100") == (
        "charts",
        "user",
        "example",
        "topic",
        "x",
        "per",
    )


def test_a_commit_ref_is_known() -> None:
    assert names_commit("abcdef1", "abcdef1" + "0" * 33)
    assert not names_commit("main", "abcdef1" + "0" * 33)
    assert not names_commit("HEAD", "abcdef1" + "0" * 33)


# ------------------------------------------------------------------- hosts


async def test_the_default_client_reaches_only_the_two_github_hosts() -> None:
    """The production client: https, two hosts, no private address."""
    assert {"api.github.com:443", "raw.githubusercontent.com:443"} == HOSTS
    http = HttpFetcher(hosts=HOSTS)
    for url, code in (
        ("https://example.org/x", "host_refused"),
        ("https://github.com/example/demo-skills", "host_refused"),
        ("https://api.github.com:8443/x", "host_refused"),
        ("https://api.github.com.example.org/x", "host_refused"),
        ("https://127.0.0.1/x", "address_refused"),
        ("http://api.github.com/x", "invalid_url"),
    ):
        with pytest.raises(FetchError) as err:
            await http.get(url)
        assert err.value.code == code, url
    default = GitHubClient()
    assert default._http.hosts == HOSTS
    assert (default._api, default._raw) == (
        "https://api.github.com",
        "https://raw.githubusercontent.com",
    )


async def test_a_redirect_to_another_host_is_refused(github: FakeGitHub) -> None:
    """SSRF: the answer of GitHub cannot send the app to another server,
    also not to one on the same address."""
    async with fake_github() as other:
        other.repos[DEMO.full_name] = github.repos[DEMO.full_name]
        path = f"/repos/{DEMO.full_name}/commits/main"
        github.redirects[path] = other.base + path
        with pytest.raises(FetchError) as err:
            await github.client().commit(DEMO, "main")
        assert err.value.code == "host_refused"
        assert other.seen == []
        # A redirect on the same host works: GitHub sends one for a
        # repository with a new name.
        github.redirects[path] = path.replace("main", "HEAD")
        assert await github.client().commit(DEMO, "main")


async def test_a_request_names_no_one(github: FakeGitHub) -> None:
    client = github.client()
    await client.search("charts")
    commit = await client.commit(DEMO, "main")
    await client.load(DEMO, commit, "skills/charts")
    assert len(github.seen) > 3
    for seen in github.seen:
        assert seen.headers["User-Agent"] == "hagent"
        allowed = {"Host", "Accept", "Accept-Encoding", "User-Agent", "Connection"}
        assert set(seen.headers) <= allowed


# -------------------------------------------------------------------- load


async def test_load_gives_the_files_of_the_commit(github: FakeGitHub) -> None:
    client = github.client()
    commit = await client.commit(DEMO, "main")
    skill = await client.load(DEMO, commit, "skills/charts")
    assert skill.commit == commit
    assert sorted(skill.files) == ["SKILL.md", "ref/colours.md", "run.sh"]
    assert skill.skipped == ()
    # The files come from the commit, not from the branch.
    raw = github.paths(f"/{DEMO.full_name}/")
    assert len(raw) == 3
    assert all(p.startswith(f"/{DEMO.full_name}/{commit}/") for p in raw)
    # A second load sends no request.
    github.seen.clear()
    assert await client.load(DEMO, commit, "skills/charts") == skill
    assert github.seen == []


async def test_a_hostile_tree_gives_only_plain_files(github: FakeGitHub) -> None:
    """No link, no submodule, no unsafe path and no large file: the app does
    not even download them."""
    deep = "/".join("d" * (MAX_DEPTH + 1))
    bad: dict[str, Any] = {
        "s/link": (SYMLINK, b"/etc/passwd"),
        "s/module": (SUBMODULE, b""),
        "s/../../escape": "x",
        "s//etc/passwd": "x",
        "s/back\\slash": "x",
        f"s/{deep}": "x",
        "s/" + "p" * (MAX_PATH + 1): "x",
        "s/big.md": b"x" * (MAX_FILE_BYTES + 1),
        "s/picture.png": b"x",
    }
    files = {"s/SKILL.md": skill_text("s"), "s/good.md": "x", "other/x.md": "x"}
    commit = github.repos[DEMO.full_name].commit({**files, **bad})
    skill = await github.client().load(DEMO, commit, "s")
    assert sorted(skill.files) == ["SKILL.md", "good.md"]
    assert len(skill.skipped) == len(bad)
    assert len(github.paths(f"/{DEMO.full_name}/")) == 2


async def test_a_link_as_skill_md_is_no_skill(github: FakeGitHub) -> None:
    commit = github.repos[DEMO.full_name].commit({"s/SKILL.md": (SYMLINK, b"/etc/x")})
    client = github.client()
    with pytest.raises(FetchError) as err:
        await client.load(DEMO, commit, "s")
    assert err.value.code == "no_skill"
    with pytest.raises(FetchError) as err:
        await client.list_source(GitHubSource(DEMO))
    assert err.value.code == "no_skill"


async def test_a_large_folder_is_refused_before_a_download(github: FakeGitHub) -> None:
    repo = github.repos[DEMO.full_name]
    many = {f"s/{i}.md": "x" for i in range(MAX_FOLDER_FILES)}
    heavy = {f"s/{i}.md": b"x" * MAX_FILE_BYTES for i in range(20)}
    client = github.client()
    for files in (many, heavy):
        commit = repo.commit({"s/SKILL.md": skill_text("s"), **files})
        with pytest.raises(FetchError) as err:
            await client.load(DEMO, commit, "s")
        assert err.value.code == "too_large"
    repo.truncated = True
    commit = repo.commit({"s/SKILL.md": skill_text("s")})
    with pytest.raises(FetchError) as err:
        await client.load(DEMO, commit, "s")
    assert err.value.code == "too_large"
    # A pasted URL names the cause too, with and without a skill in the list.
    for files in ({"s/SKILL.md": skill_text("s")}, {"README.md": "x"}):
        repo.commit(files)
        with pytest.raises(FetchError) as err:
            await github.client().list_source(GitHubSource(DEMO))
        assert err.value.code == "too_large"
        assert "too large" in err.value.message
    assert github.paths(f"/{DEMO.full_name}/") == []


@pytest.mark.parametrize(
    "files",
    [
        {f"s/{i}.md": "x" for i in range(MAX_FILES + 1)},
        {f"s/{i}.md": b"x" * 250_000 for i in range(5)},
        {"s/SKILL.md": skill_text("s", body="x" * 70_000)},
    ],
)
async def test_a_skill_over_the_format_is_refused_before_a_download(
    github: FakeGitHub, files: dict[str, Any]
) -> None:
    commit = github.repos[DEMO.full_name].commit(
        {"s/SKILL.md": skill_text("s"), **files}
    )
    with pytest.raises(FetchError) as err:
        await github.client().load(DEMO, commit, "s")
    assert err.value.code == "too_large"
    assert github.paths(f"/{DEMO.full_name}/") == []


async def test_a_file_that_the_format_skips_does_not_count(github: FakeGitHub) -> None:
    files = {f"s/a b {i}.md": "x" for i in range(MAX_FILES + 1)}
    commit = github.repos[DEMO.full_name].commit(
        {"s/SKILL.md": skill_text("s"), **files}
    )
    skill = await github.client().load(DEMO, commit, "s")
    assert (list(skill.files), len(skill.skipped)) == (["SKILL.md"], len(files))


async def test_a_download_stops_at_the_size_of_the_tree(github: FakeGitHub) -> None:
    """The limits use the sizes of the tree, so a file gets no more bytes."""
    repo = github.repos[DEMO.full_name]
    commit = repo.commit({"s/SKILL.md": skill_text("s"), "s/a.md": b"x" * 200_000})
    github.sizes["s/a.md"] = 1
    with pytest.raises(FetchError) as err:
        await github.client().load(DEMO, commit, "s")
    assert err.value.code == "content_changed"
    url = f"{github.base}/{DEMO.full_name}/{commit}/s/a.md"
    http = github.client()._http
    with pytest.raises(FetchError) as err:
        await http.get(url, max_bytes=1)
    assert err.value.code == "too_large"
    assert len((await http.get(url)).data) == 200_000


async def test_other_bytes_than_the_commit_are_refused(github: FakeGitHub) -> None:
    client = github.client()
    commit = await client.commit(DEMO, "main")
    path = f"/{DEMO.full_name}/{commit}/skills/charts/run.sh"
    github.changed[path] = b"exit 2\n"
    with pytest.raises(FetchError) as err:
        await client.load(DEMO, commit, "skills/charts")
    assert err.value.code == "content_changed"


@pytest.mark.parametrize("commit", ["main", "abc", "../../x", "A" * 40])
async def test_load_needs_a_full_commit(github: FakeGitHub, commit: str) -> None:
    with pytest.raises(FetchError) as err:
        await github.client().load(DEMO, commit, "skills/charts")
    assert err.value.code == "invalid_ref"
    assert github.seen == []


# ------------------------------------------------------------------ search


async def test_search_finds_the_skills_by_name(github: FakeGitHub) -> None:
    other = github.repos["other/unrelated"] = Repo(stars=99)
    other.commit({"a/SKILL.md": skill_text("a"), "chart/SKILL.md": skill_text("c")})
    github.repos["no/topic"] = Repo(topic=False)
    github.repos["no/topic"].commit({"charts/SKILL.md": skill_text("charts")})
    client = github.client()
    answer = await client.search("charts")
    assert answer.error is None
    assert [(s.name, s.repository, s.path) for s in answer.found] == [
        ("charts", DEMO, "skills/charts")
    ]
    assert answer.found[0].description == "Draw charts."
    # The same search again, and a search in the known repositories.
    github.seen.clear()
    assert await client.search("Charts ") == answer
    assert github.seen == []
    await client.search("tables")
    assert len(github.paths("/search/")) == 1
    assert github.paths("/repos/") == []


async def test_a_small_matching_repository_shows_each_skill(
    github: FakeGitHub,
) -> None:
    answer = await github.client().search("demo")
    assert [s.name for s in answer.found] == ["charts", "tables"]


@pytest.mark.parametrize("query", ["", "ab", "a b", "!!"])
async def test_a_short_search_sends_no_request(github: FakeGitHub, query: str) -> None:
    assert (await github.client().search(query)).found == ()
    assert github.seen == []


async def test_a_broken_skill_does_not_break_the_search(github: FakeGitHub) -> None:
    github.repos[DEMO.full_name].commit(
        {"charts/SKILL.md": "no front matter", "my-charts/SKILL.md": skill_text("ok")}
    )
    answer = await github.client().search("charts")
    assert [s.name for s in answer.found] == ["ok"]
    assert answer.error is None


async def test_a_slow_repository_costs_only_its_own_skills(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One repository that never answers, for its list and for one file."""
    with jump_clock(monkeypatch):
        slow = github.repos["other/slow-charts"] = Repo(stars=99)
        slow.commit({"charts/SKILL.md": skill_text("charts")})
        half = github.repos["other/half"] = Repo(stars=98)
        half.commit(
            {"a/charts/SKILL.md": skill_text("a"), "b/charts/SKILL.md": skill_text("b")}
        )
        github.slow = ("/repos/other/slow-charts/", "/other/half/HEAD/a/")
        client = github.client()
        # Two searches at the same time: the wait for the slow one costs the
        # second one nothing else.
        for answer in await asyncio.gather(
            client.search("charts"), client.search("chart")
        ):
            names = {(s.repository.full_name, s.name) for s in answer.found}
            assert names == {(DEMO.full_name, "charts"), ("other/half", "b")}
            assert answer.error is not None
            assert answer.error.code == "timeout"


async def test_a_slow_search_keeps_the_known_repositories(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    with jump_clock(monkeypatch):
        client = github.client()
        await client.search("charts")
        github.slow = ("/search/",)
        answer = await client.search("tables")
        assert [s.name for s in answer.found] == ["tables"]
        assert answer.error is not None
        assert answer.error.code == "timeout"


async def test_a_slow_file_of_a_pasted_place(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    with jump_clock(monkeypatch):
        client = github.client()
        commit = await client.commit(DEMO, "main")
        github.slow = (f"/{DEMO.full_name}/{commit}/skills/charts/",)
        answer = await client.list_source(GitHubSource(DEMO, "main"))
        assert [s.name for s in answer.found] == ["tables"]
        assert answer.error is not None
        assert answer.error.code == "timeout"


async def test_a_fault_of_the_app_stays_in_one_repository(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also an error that nobody expects removes only its own skill."""

    def parse(text: str) -> Any:
        if "BROKEN" in text:
            raise ZeroDivisionError
        return parse_skill(text)

    monkeypatch.setattr(github_module, "parse_skill", parse)
    other = github.repos["other/x"] = Repo(stars=99)
    other.commit({"charts/SKILL.md": skill_text("x", "BROKEN")})
    answer = await github.client().search("charts")
    assert [s.name for s in answer.found] == ["charts"]


async def test_a_pasted_place(github: FakeGitHub) -> None:
    client = github.client()
    answer = await client.list_source(GitHubSource(DEMO))
    assert [s.name for s in answer.found] == ["charts", "tables"]
    assert answer.total == 2
    answer = await client.list_source(GitHubSource(DEMO, "main", "skills/tables"))
    assert [(s.name, s.ref) for s in answer.found] == [("tables", "main")]
    for source, code in (
        (GitHubSource(DEMO, "main", "docs"), "no_skill"),
        (GitHubSource(DEMO, "no-such-ref"), "source_not_found"),
        (GitHubSource(Repository("no", "repo")), "source_not_found"),
    ):
        with pytest.raises(FetchError) as err:
            await client.list_source(source)
        assert err.value.code == code


# -------------------------------------------------------------- rate limit


async def test_a_rate_limit_stops_the_requests_until_the_reset(
    github: FakeGitHub,
) -> None:
    clock = Clock()
    client = github.client(clock=clock)
    github.refuse["core"] = (
        403,
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(clock.now + 600))},
    )
    with pytest.raises(RateLimitError) as err:
        await client.commit(DEMO, "main")
    assert err.value.retry_at == clock.now + 600
    github.refuse.clear()
    github.seen.clear()
    clock.now += 599
    with pytest.raises(RateLimitError):
        await client.commit(DEMO, "main")
    assert github.seen == []
    clock.now += 2
    assert await client.commit(DEMO, "main")


@pytest.mark.parametrize(
    ("headers", "wait"),
    [
        ({"retry-after": "30"}, 30),
        ({"x-ratelimit-reset": "99999999999"}, MAX_WAIT),
        ({"retry-after": "nan", "x-ratelimit-reset": "x"}, 60),
        ({"retry-after": "-5"}, 1),
        ({}, 60),
    ],
)
async def test_the_wait_has_limits(
    github: FakeGitHub, headers: dict[str, str], wait: float
) -> None:
    clock = Clock()
    github.refuse["search"] = (429, headers)
    answer = await github.client(clock=clock).search("charts")
    assert isinstance(answer.error, RateLimitError)
    assert answer.error.retry_at == clock.now + wait


async def test_a_limit_keeps_the_skills_that_the_app_knows(
    github: FakeGitHub,
) -> None:
    """The search quota ends first. The app still searches the repositories
    that it knows."""
    client = github.client()
    await client.search("charts")
    github.refuse["search"] = (403, {"x-ratelimit-remaining": "0"})
    answer = await client.search("tables")
    assert [s.name for s in answer.found] == ["tables"]
    assert isinstance(answer.error, RateLimitError)


async def test_an_error_of_github_is_an_answer(github: FakeGitHub) -> None:
    github.refuse["search"] = (500, {})
    answer = await github.client().search("charts")
    assert answer.found == ()
    assert answer.error is not None
    assert answer.error.code == "http_error"
