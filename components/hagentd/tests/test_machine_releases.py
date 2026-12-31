"""TASK-299.3: a newer release of its template, as a branch for an agent."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.machine.origin_news import NewsDesk, OriginNews
from hagent_app.machine.releases import SUFFIX, TemplateReleases
from hagent_app.skills.fetch import HttpStatusError
from test_machine_origin import REPO, Machine, World, register, run
from test_machine_origin import world as world  # noqa: PLC0414 - the fixture

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="no git")

HUB = "https://github.example/a/b/releases/download"
OLD, NEW, NEXT = (f"{HUB}/tpl-v1.{n}.0/machine.tar.xz" for n in (2, 3, 4))
SOURCE = "a/tpl"


@dataclass
class Hub:
    """The publisher and the operator."""

    world: World
    folder: Path
    image: str = OLD
    bundles: dict[str, Path] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    gets: list[str] = field(default_factory=list)

    async def save(self, url: str, path: Path, **_: Any) -> None:
        self.gets.append(url)
        if url not in self.bundles:
            raise HttpStatusError(404, {})
        await asyncio.to_thread(shutil.copy, self.bundles[url], path)

    async def release(self, address: str, minor: int, files: dict[str, str]) -> str:
        """The first commit of ``/srv/agent`` in an image, and its bundle."""
        repo = self.folder / f"v{minor}"

        def make() -> str:
            repo.mkdir()
            date = f"@{1_700_000_000 + minor} +0000"
            env = self.world.one.env | {
                "GIT_AUTHOR_DATE": date,
                "GIT_COMMITTER_DATE": date,
            }

            def git(*args: str) -> str:
                return run(repo, env, "git", *args).ok()

            git("init", "-q", "-b", "main")
            for name, text in files.items():
                (repo / name).write_text(text)
            git("add", "-A")
            git("commit", "-q", "-m", f"Start from {SOURCE} tpl-v1.{minor}.0")
            git("bundle", "create", "-q", "../v.bundle", "main")
            (self.folder / "v.bundle").rename(self.folder / f"v{minor}.bundle")
            return git("rev-parse", "HEAD")

        found = await asyncio.to_thread(make)
        self.bundles[address + SUFFIX] = self.folder / f"v{minor}.bundle"
        return found

    async def look(self) -> list[dict[str, Any]]:
        """The new messages, after two looks of the app."""
        for _ in range(2):
            await self.world.repos.poll()
            await self.world.repos.idle()
        found, self.events = self.events, []
        return found

    async def offers(self) -> set[str]:
        return {
            r.removeprefix("refs/heads/")
            for r in await self.world.refs()
            if r.startswith("refs/heads/template/")
        }


FILES = {"loop.py": "a\nb\nc\nd\ne\nf\ng\n", "gone.py": "x\n"}
FILES_NEW = {"loop.py": "A\nb\nc\nd\ne\nf\ng\n", "new.py": "y\n"}


@pytest.fixture
async def hub(world: World, tmp_path: Path) -> AsyncIterator[Hub]:
    """An agent that started from v1.2.0 and has an own change."""
    folder = tmp_path / "hub"
    folder.mkdir()
    found = Hub(world, folder)
    await found.release(OLD, 2, FILES)

    async def tell(_agent: str, event: dict[str, Any]) -> bool:
        found.events.append(event)
        return True

    async def started(_agent: str) -> tuple[str, str]:
        return OLD, OLD

    world.repos.news = OriginNews(
        world.repos.origins, NewsDesk(tell, str, lambda *_: None), 0
    )
    world.repos.releases = TemplateReleases(
        world.repos.origins,
        found,  # type: ignore[arg-type]
        tmp_path / "work",
        image=lambda: found.image,
        started=started,
    )
    await world.one.start(commit=False)
    await take(world.one, found.folder / "v2.bundle")
    await register(world, path="/work")
    await world.set(remote=None)
    (await world.one.git("push", "-q", "origin", "main")).ok()
    yield found


async def take(machine: Machine, bundle: Path) -> None:
    """The machine starts with the files of the image."""
    (await machine.git("fetch", "-q", str(bundle), "main")).ok()
    (await machine.git("reset", "-q", "--hard", "FETCH_HEAD")).ok()
    path = machine.work / "loop.py"
    path.write_text(path.read_text().replace("g\n", "mine\n"))
    (await machine.git("commit", "-q", "-am", "own")).ok()


async def merge(machine: Machine, branch: str) -> None:
    (await machine.git("fetch", "-q", "--prune", "origin")).ok()
    (await machine.git("merge", "-q", "--no-edit", f"origin/{branch}")).ok()


@pytest.mark.parametrize("way", ["origin", "copy"])
async def test_an_agent_takes_two_releases_and_keeps_its_change(
    hub: Hub, way: str
) -> None:
    world, one = hub.world, hub.world.one
    assert await hub.look() == []
    # The agent started from the image of the operator: no download.
    assert hub.gets == []
    if way == "copy":
        await world.set(remote=None, way="copy")
    await hub.release(NEW, 3, FILES_NEW)
    hub.image = NEW
    (event,) = await hub.look()
    assert "template/v1.3.0" in event["template"]
    assert [b["branch"] for b in event["branches"]] == ["template/v1.3.0"]
    # The page shows it, also after the agent took it.
    assert (await world.view())["template"] == {"version": "v1.3.0", "state": "offered"}
    await merge(one, "template/v1.3.0")
    assert (one.work / "loop.py").read_text() == "A\nb\nc\nd\ne\nf\nmine\n"
    assert (one.work / "new.py").exists()
    assert not (one.work / "gone.py").exists()
    # The next release merges in the same way, and takes the place of the last one.
    await hub.release(NEXT, 4, FILES_NEW | {"loop.py": "A\nb\nc\nD\ne\nf\ng\n"})
    hub.image = NEXT
    assert len(await hub.look()) == 1
    assert await hub.offers() == {"template/v1.4.0"}
    await merge(one, "template/v1.4.0")
    assert (one.work / "loop.py").read_text() == "A\nb\nc\nD\ne\nf\nmine\n"


@pytest.mark.parametrize(
    "case",
    [
        "another place",
        "older",
        "no bundle",
        "no release",
        "another source",
        "same files",
    ],
)
async def test_what_gives_no_offer(hub: Hub, case: str) -> None:
    address, minor = NEW, 3
    if case == "another place":
        address = NEW.replace("a/b", "c/d")
    elif case == "older":
        minor = 1
    elif case == "same files":
        # The agent took them with no merge.
        for name, text in FILES_NEW.items():
            (hub.world.one.work / name).write_text(text)
        for args in (("rm", "-q", "gone.py"), ("add", "-A"), ("commit", "-qm", "own")):
            (await hub.world.one.git(*args)).ok()
        (await hub.world.one.git("push", "-q", "origin", "main")).ok()
    await hub.release(address, minor, FILES_NEW)
    if case == "no bundle":
        hub.bundles.clear()
    elif case in {"no release", "another source"}:
        repo = hub.folder / "v3"
        subject = "hello" if case == "no release" else "Start from c/other v1.3.0"
        env = hub.world.one.env

        def change() -> None:
            run(repo, env, "git", "commit", "-q", "--amend", "-m", subject).ok()
            run(repo, env, "git", "bundle", "create", "-q", "../v3.bundle", "main").ok()

        await asyncio.to_thread(change)
    hub.image = address
    assert await hub.look() == []
    assert await hub.offers() == set()


async def test_main_says_what_the_agent_has(hub: Hub) -> None:
    """The operator goes back to an older image, and the agent registers again."""
    world, one = hub.world, hub.world.one
    await hub.release(NEXT, 4, FILES | {"new.py": "4\n"})
    await hub.release(NEW, 3, FILES_NEW)
    hub.image = NEXT
    assert len(await hub.look()) == 1
    await merge(one, "template/v1.4.0")

    async def again() -> None:
        await world.repos.unregister(one.agent_id, REPO)
        await register(world, path="/work")
        await world.set(remote=None)
        (await one.git("push", "-q", "origin", "main")).ok()

    await again()
    hub.image = NEW
    assert await hub.look() == []
    assert await hub.offers() == set()
    # The last release in main is the base of the next one: v1.3 is not in between.
    last = NEW.replace("1.3", "1.5")
    await hub.release(last, 5, FILES | {"new.py": "z\n"})
    hub.image = last
    assert len(await hub.look()) == 1
    # The repository is new, so the open offer comes again.
    await again()
    assert len(await hub.look()) == 1
    await merge(one, "template/v1.5.0")
    assert (one.work / "loop.py").read_text() == "a\nb\nc\nd\ne\nf\nmine\n"
    assert (one.work / "new.py").read_text() == "z\n"


async def test_a_branch_of_the_agent_stays(hub: Hub) -> None:
    one = hub.world.one
    own = {"template/v1.3.0", "template/notes"}
    for branch in own:
        (await one.git("push", "-q", "origin", f"main:{branch}")).ok()
    assert await hub.look() == []
    for address, minor in ((NEW, 3), (NEXT, 4)):
        await hub.release(address, minor, FILES_NEW | {"new.py": str(minor)})
        hub.image = address
        (event,) = await hub.look()
        name = {3: "template/v1.3.0-2", 4: "template/v1.4.0"}[minor]
        assert [b["branch"] for b in event["branches"]] == [name]
        assert await hub.offers() == own | {name}
    # It goes on with its own branch, also below the name of the last offer.
    (await one.git("commit", "-q", "--allow-empty", "-m", "more")).ok()
    (await one.git("push", "-q", "origin", "main:template/notes")).ok()
    (await one.git("push", "-q", "origin", "main:template/v1.3.0-2")).ok()
    assert await hub.look() == []
    assert await hub.offers() == own | {"template/v1.3.0-2", "template/v1.4.0"}


async def test_a_refused_release_does_not_come_back(hub: Hub) -> None:
    world, one = hub.world, hub.world.one
    await hub.release(NEW, 3, FILES_NEW)
    hub.image = NEW
    assert len(await hub.look()) == 1
    offer = "template/v1.3.0"
    (await one.git("push", "-f", "origin", f"main:{offer}")).refused("hagent made this")
    (await one.git("push", "-q", "origin", "--delete", offer)).ok()
    # The app starts again.
    assert world.repos.releases is not None
    world.repos.releases._done.clear()
    assert await hub.look() == []
    assert await hub.offers() == set()
    assert (await world.view())["template"] == {"version": "v1.3.0", "state": "refused"}
