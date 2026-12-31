"""The skill installer (TASK-230): find, preview, install, update and
remove a skill of GitHub, and the use of it by a code agent. A fake GitHub
answers."""

from __future__ import annotations

import ast
import asyncio
import builtins
import io
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import hagent_app
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.settings import SettingsComponent
from hagent_app.skills.component import SkillsComponent
from hagent_app.skills.service import SkillLibrary
from helpers.agents import definition
from helpers.fake_github import SCRIPT, FakeGitHub, Repo, fake_github, skill_text
from helpers.fake_ha import FakeHA

REPO = "example/demo-skills"
URL = f"https://github.com/{REPO}"
MARK = "SKILL_MARK_DESCRIPTION"


@dataclass
class Api:
    session: aiohttp.ClientSession
    base: str
    github: FakeGitHub
    skills: SkillsComponent
    folder: Path

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def ok(self, method: str, path: str, body: Any = None) -> Any:
        status, data = await self.call(method, path, body)
        assert status in {200, 201}, data
        return data

    async def refused(
        self, status: int, code: str, method: str, path: str, body: Any = None
    ) -> Any:
        found, data = await self.call(method, path, body)
        assert (found, data["error"]["code"]) == (status, code), data
        return data["error"]

    async def find(self, query: str) -> Any:
        async with self.session.get(
            self.base + "/api/skills/find", params={"q": query}
        ) as resp:
            assert resp.status == 200
            return await resp.json()

    async def install(self, path: str, **change: Any) -> Any:
        """Preview a skill and install what the preview shows."""
        body = {"kind": "github", "url": URL, "path": path, **change}
        seen = await self.ok("POST", "/api/skills/import", {**body, "dry_run": True})
        body |= {"commit": seen["source"]["pin"], "sha256": seen["sha256"]}
        return (await self.ok("POST", "/api/skills/import", body))["skill"]


@pytest.fixture
async def api(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Api]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    async with fake_github() as github:
        github.repos[REPO] = Repo()
        github.repos[REPO].commit(
            {
                "skills/charts/SKILL.md": skill_text("charts", MARK),
                "skills/charts/run.sh": (SCRIPT, b"#!/bin/sh\ntouch /tmp/x\n"),
                "skills/writing-plans/SKILL.md": skill_text("writing-plans"),
                "again/SKILL.md": skill_text("charts", "Other charts."),
            }
        )
        http = HttpServer(host="127.0.0.1", port=0)
        settings = SettingsComponent(http.events)
        agents = AgentsComponent(http.events)
        skills = SkillsComponent(http.events, github=github.client())
        settings.shared_skills = skills.shared_names
        for component in (settings, agents, skills):
            http.add_routes(component.routes())
        app = App(config, [settings, agents, skills, http])
        await app.start()
        try:
            async with aiohttp.ClientSession() as session:
                base = f"http://127.0.0.1:{http.port}"
                yield Api(session, base, github, skills, tmp_path)
        finally:
            await app.stop()


def forget_commits(api: Api) -> None:
    """The end of the minute in which the app keeps the commit of a branch."""
    api.skills.library()._github._commits._items.clear()


# -------------------------------------------------------------------- find


# ----------------------------------------------------------------- install


async def test_the_preview_shows_what_the_install_saves(api: Api) -> None:
    body = {"kind": "github", "url": URL, "path": "skills/charts"}
    seen = await api.ok("POST", "/api/skills/import", {**body, "dry_run": True})
    commit = api.github.repos[REPO].refs["main"]
    assert seen["source"] == {
        "kind": "git",
        "url": URL,
        "ref": "HEAD",
        "path": "skills/charts",
        "pin": commit,
    }
    assert seen["text"] == skill_text("charts", MARK)
    assert seen["file_text"] == {"run.sh": "#!/bin/sh\ntouch /tmp/x\n"}
    assert seen["commit_link"] is False
    assert (await api.ok("GET", "/api/skills"))["skills"] == []
    # No install without the preview.
    await api.refused(422, "preview_needed", "POST", "/api/skills/import", body)
    body |= {"commit": commit, "sha256": "0" * 64}
    await api.refused(409, "content_changed", "POST", "/api/skills/import", body)
    # A new commit after the preview changes nothing: the install takes the
    # commit that the operator saw.
    new = api.github.repos[REPO].commit(
        {"skills/charts/SKILL.md": skill_text("charts")}
    )
    forget_commits(api)
    again = {**body, "commit": None, "dry_run": True}
    later = await api.ok("POST", "/api/skills/import", again)
    assert later["source"]["pin"] == new
    body |= {"sha256": seen["sha256"]}
    skill = (await api.ok("POST", "/api/skills/import", body))["skill"]
    assert skill["source"]["pin"] == commit
    stored = await api.ok("GET", f"/api/skills/{skill['id']}")
    assert stored["current"]["text"] == seen["text"]
    assert sorted(stored["current"]["file_text"]) == ["run.sh"]


async def test_an_install_runs_and_writes_nothing(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the app's isolated scanner can start. Its input is text on a pipe."""
    marker = api.folder / "ran"
    files = {
        "SKILL.md": skill_text("charts", MARK),
        "run.sh": f'#!/bin/sh\ntouch "{marker}"\n',
        "probe.py": f"from pathlib import Path\nPath({str(marker)!r}).touch()\n",
    }
    api.github.repos[REPO].commit(
        {
            f"skills/charts/{name}": (SCRIPT, text.encode())
            for name, text in files.items()
        }
    )
    sent: list[dict[str, str]] = []
    popen = subprocess.Popen
    communicate = popen.communicate

    def scanner(
        command: list[str], *, env: dict[str, str], stdin: int, stdout: int
    ) -> subprocess.Popen[bytes]:
        scan = [sys.executable, "-I", "-m", "hagent_app.skills.scan"]
        assert command == [*scan, "4.0"]  # seconds of CPU
        assert env == {}
        assert stdin == stdout == subprocess.PIPE
        assert not sent
        return popen(command, env=env, stdin=stdin, stdout=stdout)

    def exchange(
        process: subprocess.Popen[bytes], data: bytes, *, timeout: float
    ) -> tuple[bytes, bytes]:
        sent.append(json.loads(data))
        output, error = communicate(process, data, timeout=timeout)
        assert process.returncode == 0
        scanned = [json.loads(line) for line in output.splitlines()]
        assert {row["file"] for row in scanned if "threats" in row} == files.keys()
        return output, error

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("unexpected process or file access during install")

    # Popen wraps the two pipe descriptors with io.open. No path is needed,
    # even for a temporary copy of the skill.
    real_open = io.open

    def pipe(fd: int, *args: Any, **kwargs: Any) -> Any:
        assert isinstance(fd, int)
        return real_open(fd, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(asyncio, "create_subprocess_exec", refuse)
        guard.setattr(asyncio, "create_subprocess_shell", refuse)
        guard.setattr(os, "system", refuse)
        guard.setattr(popen, "communicate", exchange)
        guard.setattr(subprocess, "Popen", scanner)
        guard.setattr(builtins, "open", refuse)
        guard.setattr(io, "open", pipe)
        guard.setattr(os, "open", refuse)
        await api.install("skills/charts")
    assert sent == [files]
    # Importing probe.py or running either script would create the marker.
    assert not marker.exists()
    [skill] = await api.skills.library().list_skills("shared")
    version = await api.skills.library().read_version(skill.id, None)
    assert version is not None
    assert version.files == {k: v for k, v in files.items() if k != "SKILL.md"}
    names = {p.name for p in api.folder.rglob("*")}
    assert not names & {*files, "charts"}


async def test_the_size_limits_hold(api: Api) -> None:
    """AC #2: the cap of one file, of the count and of the whole skill."""
    repo = api.github.repos[REPO]
    body = {"kind": "github", "url": URL, "path": "a", "dry_run": True}
    for files in (
        {f"a/{i}.md": "x" for i in range(60)},
        {f"a/{i}.md": b"x" * 250_000 for i in range(6)},
    ):
        body["ref"] = repo.commit({"a/SKILL.md": skill_text("a"), **files})
        await api.refused(413, "too_large", "POST", "/api/skills/import", body)


async def test_a_skill_that_no_agent_can_load_is_refused(api: Api) -> None:
    """The rules of the harness loader are more strict than the format."""
    text = "---\nname: a\ndescription: A.\nwhen_to_use: [x]\n---\nx\n"
    api.github.repos[REPO].commit({"a/SKILL.md": text})
    body = {"kind": "github", "url": URL, "path": "a", "dry_run": True}
    error = await api.refused(422, "invalid_skill", "POST", "/api/skills/import", body)
    assert "when_to_use" in error["message"]
    assert "\n" not in error["message"]


# ------------------------------------------------------------------ remove


async def test_a_skill_in_use_stays(api: Api) -> None:
    skill = await api.install("skills/charts")
    path = f"/api/skills/{skill['id']}"
    setting = "machine.library_skills_default"
    data = definition(name="Plot", skills=[{"name": "charts"}])
    agent = await api.ok("POST", "/api/agents", {"definition": data})
    await api.ok("PATCH", "/api/settings", {setting: ["charts"]})
    error = await api.refused(409, "skill_in_use", "DELETE", path)
    assert error["details"] == {
        "agents": [{"id": agent["id"], "name": "Plot"}],
        "new_agents_of": ["machine"],
    }
    # Both give the skill free.
    await api.ok("PATCH", "/api/settings", {setting: []})
    await api.refused(409, "skill_in_use", "DELETE", path)
    await api.ok("DELETE", f"/api/agents/{agent['id']}")
    await api.ok("DELETE", path)
    # The name is unknown again.
    await api.refused(
        422, "settings_invalid", "PATCH", "/api/settings", {setting: ["charts"]}
    )


# ------------------------------------------------------------ operator only


async def test_a_page_of_a_machine_cannot_install(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The whole app: a page on a sandbox origin gets no route of the
    finder, so it cannot use the session of the operator."""
    config = Config(
        ha_url=fake_ha.url,
        ha_token=fake_ha.token,
        data_dir=tmp_path,
        port=0,
        options={"ingress": {"allowed_addresses": ["127.0.0.1"]}},
    )
    components = default_components()
    app = App(config, components)
    await app.start()
    try:
        http = next(c for c in components if isinstance(c, HttpServer))
        # The wiring: the settings read the names of the shared skills.
        parts = {c.name: c for c in components}
        assert parts["settings"].shared_skills() == frozenset()  # type: ignore[attr-defined]
        base = f"http://127.0.0.1:{http.port}"
        async with aiohttp.ClientSession() as session:
            for origin in ("http://127.0.0.1:1", "https://example.org", "null"):
                async with session.post(
                    base + "/api/skills/import",
                    json={"kind": "github", "url": URL},
                    headers={"Origin": origin},
                ) as resp:
                    assert resp.status == 403, origin
                    data = await resp.json()
                    assert data["error"]["code"] == "foreign_origin"
    finally:
        await app.stop()


def test_only_the_routes_change_the_shared_library() -> None:
    """Each caller of a method that changes the shared library is a route of
    the management API. A tool with any name gets an object with no such
    method."""
    writers = {"create", "edit", "import_skill", "update", "promote", "delete"}
    for name in writers | {"preview", "preview_update", "find"}:
        assert callable(getattr(SkillLibrary, name)), name
    source = Path(hagent_app.__file__).parent
    found: dict[str, set[str]] = {}
    for file in source.rglob("*.py"):
        if file.name == "service.py" and file.parent.name == "skills":
            continue
        text = file.read_text()
        if "skill" not in text.lower() and "library" not in text.lower():
            continue
        for node in ast.walk(ast.parse(text)):
            # ``self.library().update``, ``self._skills.delete`` and others.
            if isinstance(node, ast.Attribute) and node.attr in writers:
                owner = ast.unparse(node.value).lower()
                if node.attr in {"import_skill", "promote"} or (
                    "skill" in owner or "library" in owner
                ):
                    found.setdefault(node.attr, set()).add(
                        file.relative_to(source).as_posix()
                    )
    assert found == {name: {"skills/component.py"} for name in writers}
