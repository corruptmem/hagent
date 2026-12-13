"""The export and restore of the agent state (TASK-209.3).

The main test runs the app with a code agent and a pipeline agent, exports
its data folder while it runs, restores the export into an empty folder and
starts the app on that folder. Each agent comes back with its definition,
its version history, its repository (the same commits) and the settings.
"""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.app import App, AppContext
from hagent_app.backup import control
from hagent_app.backup import export as ex
from hagent_app.backup.__main__ import main as backup_main
from hagent_app.backup.control import BackupComponent
from hagent_app.backup.gate import GIT_WRITES
from hagent_app.backup.snapshot import SNAPSHOT_DIR, begin_backup, database_files
from hagent_app.code.spill_store import SPILL_FOLDER
from hagent_app.config import Config
from hagent_app.envs.builder import CACHE_DIR, ENVS_DIR
from hagent_app.http import ChangeEvent, HttpServer
from hagent_app.link.secret import SECRET_FILE, load_or_create_secret
from hagent_app.repos.component import ReposComponent
from hagent_app.repos.git import BRANCH_REF, Git
from hagent_app.repos.service import RepoService
from hagent_app.sandbox.service import PROBE_DIR, SCRATCH_DIR
from hagent_app.settings import SettingsComponent
from hagent_app.skills.component import _IMPORTS_DIR
from hagent_app.workspace.files import WORKSPACES_DIR
from helpers.agents import definition
from helpers.fake_ha import FakeHA

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

API_KEY = "sk-export-test-0123456789abcdefghij"  # a test value, not a key
OPTIONS_KEY = "sk-options-test-0123456789abcdefgh"


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    """A short folder for the control socket (at most 107 bytes)."""
    with tempfile.TemporaryDirectory(prefix="hagent-", dir="/tmp") as path:
        yield Path(path)


@dataclass
class Running:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    repos: ReposComponent
    events: list[ChangeEvent]
    commands: list[str]

    @property
    def service(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def create(self, **changes: Any) -> dict[str, Any]:
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(**changes)}
        )
        assert status == 201, data
        await self.repos.idle()
        return data  # type: ignore[no-any-return]

    async def put(self, agent: dict[str, Any], **changes: Any) -> dict[str, Any]:
        new = json.loads(json.dumps(agent["definition"]))
        new.update(changes)
        status, data = await self.call(
            "PUT",
            f"/api/agents/{agent['id']}",
            {"definition": new, "base_version": agent["version"]},
        )
        assert status == 200, data
        await self.repos.idle()
        return data  # type: ignore[no-any-return]


@asynccontextmanager
async def _app(
    fake_ha: FakeHA, data: Path, sock: Path | None = None
) -> AsyncIterator[Running]:
    """The app with the settings, agents, repos and HTTP components, and
    the backup component when ``sock`` is set."""
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events)
    events: list[ChangeEvent] = []
    http.events.subscribe(events.append)
    commands: list[str] = []
    components: list[Any] = [settings, agents, repos, http]
    if sock is not None:
        backup = BackupComponent(sock)
        original = backup.command

        async def command(name: str) -> dict[str, Any]:
            commands.append(name)
            return await original(name)

        backup.command = command  # type: ignore[method-assign]
        components.insert(0, backup)
    app = App(config, components)
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Running(
                session, f"http://127.0.0.1:{http.port}", ctx, repos, events, commands
            )
    finally:
        await app.stop()
        GIT_WRITES.resume()


async def _shas(git: Git) -> list[str]:
    return (await git.text("log", "--format=%H", BRANCH_REF)).split()


async def _versions(ctx: AppContext) -> list[tuple[Any, ...]]:
    def read(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
        return list(
            conn.execute(
                "SELECT agent_id, version, definition FROM agent_versions "
                "ORDER BY agent_id, version"
            )
        )

    return await ctx.db.run(read)


async def _cli(*argv: str) -> int:
    # The command runs its own event loop, as in the container.
    return await asyncio.to_thread(backup_main, list(argv))


def _members(archive: Path) -> list[tarfile.TarInfo]:
    with tarfile.open(archive, "r:gz") as tar:
        return tar.getmembers()


# ------------------------------------------------------------ round trip


@dataclass
class Before:
    code: dict[str, Any]
    pipeline: dict[str, Any]
    shas: list[str]
    versions: list[tuple[Any, ...]]
    settings: dict[str, Any]
    installation_id: str
    secret: str
    brain: str
    borrowed: str


async def _fill(old: Running, data: Path) -> Before:
    """A code agent with two commits and three versions, a pipeline agent
    with two versions, a setting, a provider key and left-out files."""
    status, _ = await old.call(
        "PATCH", "/api/settings", {"code.workspace_quota_mb": 300}
    )
    assert status == 200
    status, _ = await old.call("PUT", "/api/settings/keys/openai", {"key": API_KEY})
    assert status == 200
    code = await old.create(kind="code", name="Heating")
    code = await old.put(code, instructions="Keep the rooms at 20 °C.")
    code = await old.put(code, operator_instructions="Never above 60 °C.")
    pipeline = await old.create(name="Lights")
    pipeline = await old.put(pipeline, instructions="Turn off at night.")
    tree = old.service.paths(code["id"]).tree
    # A file of the agent that no commit holds yet, and a link to a path
    # outside the data folder.
    (tree / "state" / "notes.md").write_text("Boiler serviced.\n")
    (tree / "state" / "escape").symlink_to("/etc/passwd")
    secret = load_or_create_secret(data)
    for name in (WORKSPACES_DIR, ENVS_DIR, CACHE_DIR, SPILL_FOLDER):
        (data / name).mkdir(exist_ok=True)
        (data / name / "file.txt").write_text("left out")
    (data / "options.json").write_text(
        json.dumps({"providers": {"openai_api_key": OPTIONS_KEY}})
    )
    shas = await _shas(old.service.git(code["id"]))
    assert len(shas) >= 2
    # A brain commit (TASK-200): the brain repository is in the export.
    await old.service.ensure_brain(code["id"])
    (tree / ".hagent" / "chat.jsonl").write_text('{"text": "hello"}\n')
    brain_sha = await old.service.commit_brain(code["id"], "Conversation turn 1")
    assert brain_sha is not None
    # A blob of main that the brain repository reads through its alternates.
    borrowed = (
        await old.service.git(code["id"]).text("rev-parse", f"{BRANCH_REF}:AGENTS.md")
    ).strip()
    _, settings = await old.call("GET", "/api/settings")
    assert settings["keys"]["openai"]["source"] == "settings"
    return Before(
        code,
        pipeline,
        shas,
        await _versions(old.ctx),
        settings,
        old.ctx.installation_id,
        secret,
        brain_sha,
        borrowed,
    )


def _check_file(archive: Path, data: Path, fake_ha: FakeHA) -> None:
    """The file: private, without the left-out entries and without secrets."""
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    members = _members(archive)
    names = {m.name for m in members}
    assert members[0].name == ex.MANIFEST
    assert "data/hagent.db" in names
    assert any(n.endswith("/brain/HEAD") and "/agents/" in n for n in names)
    assert f"data/{SECRET_FILE}" in names
    for name in names:
        assert not re.search(r"-(wal|shm|journal)$", name), name
        top = name.split("/")[1] if name.startswith("data/") else None
        assert top not in ex.LEFT_OUT, name
    raw = gzip.decompress(archive.read_bytes())
    for value in (API_KEY, OPTIONS_KEY, fake_ha.token):
        assert value.encode() not in raw
    # The tree keeps its numeric owner.
    notes = next(m for m in members if m.name.endswith("state/notes.md"))
    assert notes.uid == os.getuid()
    # No snapshot is left in the old data folder.
    assert not list((data / SNAPSHOT_DIR).glob("*.snapshot"))


async def _check_back(back: Running, before: Before) -> None:
    assert back.ctx.installation_id == before.installation_id
    for agent in (before.code, before.pipeline):
        status, found = await back.call("GET", f"/api/agents/{agent['id']}")
        assert status == 200
        assert found["definition"] == agent["definition"]
        assert found["version"] == agent["version"]
    assert await _versions(back.ctx) == before.versions
    await back.repos.idle()
    git = back.service.git(before.code["id"])
    assert await _shas(git) == before.shas
    fsck = await asyncio.to_thread(
        subprocess.run,
        git.argv("fsck", "--strict"),
        env=git.environment(),
        capture_output=True,
        check=False,
    )
    assert fsck.returncode == 0, fsck.stderr
    # The brain repository came back, and its relative alternates path
    # still names the objects of the agent repository (TASK-200).
    brain_git = back.service.brain_git(before.code["id"])
    assert await back.service.brain_head(before.code["id"]) == before.brain
    assert await brain_git.read_blob(before.borrowed)
    chat = await brain_git.text(
        "cat-file", "blob", f"{before.brain}:.hagent/chat.jsonl"
    )
    assert chat == '{"text": "hello"}\n'
    tree = back.service.paths(before.code["id"]).tree
    assert (tree / "state" / "notes.md").read_text() == "Boiler serviced.\n"
    assert not (tree / "state" / "escape").is_symlink()
    # The repository was intact: the sync restored no protected file.
    assert not [e for e in back.events if e.action == "protected_file_restored"]
    _, settings = await back.call("GET", "/api/settings")
    assert settings["settings"] == before.settings["settings"]
    assert settings["settings"]["code.workspace_quota_mb"] == 300
    # The provider key stays behind.
    assert settings["keys"]["openai"]["source"] != "settings"


async def test_an_export_and_a_restore_bring_back_each_agent(
    fake_ha: FakeHA,
    tmp_path: Path,
    sock_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data, new = tmp_path / "data", tmp_path / "new"
    sock = sock_dir / "control.sock"
    monkeypatch.setenv(control.SOCKET_ENV, str(sock))
    monkeypatch.setenv("HAGENT_DATA_DIR", str(data))
    monkeypatch.setenv("HAGENT_HA_TOKEN", "unused")
    archive = tmp_path / "out" / "export.tar.gz"
    async with _app(fake_ha, data, sock) as old:
        before = await _fill(old, data)
        assert await _cli("export", "--output", str(archive)) == 0
        # The export paused the git writes of the running app, and resumed.
        assert old.commands == ["pause", "resume"]
        assert not GIT_WRITES.paused
    _check_file(archive, data, fake_ha)

    assert await _cli("restore", str(archive), "--data-dir", str(new)) == 0
    assert stat.S_IMODE(new.stat().st_mode) == 0o700
    assert (new / SECRET_FILE).read_text() == before.secret
    assert not (new / "options.json").exists()
    assert not (new / WORKSPACES_DIR).exists()
    async with _app(fake_ha, new) as back:
        await _check_back(back, before)


# ------------------------------------------------------------ the export


def _config(fake_ha: FakeHA, data: Path) -> Config:
    return Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data)


async def _stopped_app(fake_ha: FakeHA, data: Path) -> str:
    app = App(_config(fake_ha, data), [])
    ctx = await app.start()
    await app.stop()
    return ctx.installation_id


async def test_an_export_of_a_stopped_app_needs_no_pause(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    out = ex.default_output(data)
    result = await ex.export(_config(fake_ha, data), out, control=sock_dir / "none")
    assert result.path == out
    assert out.parent == data / ex.EXPORT_DIR
    assert stat.S_IMODE(out.parent.stat().st_mode) == 0o700
    # A second export leaves the first one out.
    second = out.with_name("second.tar.gz")
    await ex.export(_config(fake_ha, data), second, control=sock_dir / "none")
    assert not [m for m in _members(second) if ex.EXPORT_DIR in m.name]
    assert not [p.name for p in out.parent.iterdir() if p.name.startswith(".")]


async def test_an_export_refuses_an_existing_file(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    out = tmp_path / "x.tar.gz"
    out.write_text("keep")
    with pytest.raises(ex.ExportError, match="exists"):
        await ex.export(_config(fake_ha, data), out, control=sock_dir / "none")
    assert out.read_text() == "keep"


async def test_an_export_refuses_to_run_during_a_backup(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    config = _config(fake_ha, data)
    begin_backup(data, database_files(config))
    with pytest.raises(ex.ExportError, match="HA backup"):
        await ex.export(config, tmp_path / "x.tar.gz", control=sock_dir / "none")
    assert not (tmp_path / "x.tar.gz").exists()


def test_the_left_out_entries_match_the_app_and_the_ha_backup() -> None:
    names = {
        WORKSPACES_DIR,
        SPILL_FOLDER,
        ENVS_DIR,
        CACHE_DIR,
        _IMPORTS_DIR,
        PROBE_DIR,
        SCRATCH_DIR,
    }
    assert names <= set(ex.LEFT_OUT)
    config = Path(__file__).parents[2] / "hagent" / "config.yaml"
    text = config.read_text()
    block = text[text.index("backup_exclude:") :].split("\noptions:")[0]
    excluded = set(re.findall(r'"\*/([^"/*]+)"', block))
    assert excluded
    assert excluded <= set(ex.LEFT_OUT)


# ------------------------------------------------------------ the restore


async def test_a_restore_refuses_a_folder_that_is_not_empty(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    out = tmp_path / "x.tar.gz"
    await ex.export(_config(fake_ha, data), out, control=sock_dir / "none")
    target = tmp_path / "target"
    target.mkdir()
    (target / "options.json").write_text("{}")
    with pytest.raises(ex.ExportError, match="not empty"):
        ex.restore(out, target)
    assert [p.name for p in target.iterdir()] == ["options.json"]


async def test_a_restore_with_a_new_identity(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    first = await _stopped_app(fake_ha, data)
    load_or_create_secret(data)
    out = tmp_path / "x.tar.gz"
    await ex.export(_config(fake_ha, data), out, control=sock_dir / "none")
    target = tmp_path / "target"
    assert (
        await _cli("restore", str(out), "--data-dir", str(target), "--new-identity")
        == 0
    )
    assert not (target / SECRET_FILE).exists()
    assert await _stopped_app(fake_ha, target) != first


def _archive(path: Path, manifest: dict[str, Any], extra: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, body in [
            (ex.MANIFEST, json.dumps(manifest).encode()),
            *extra.items(),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))


async def test_a_restore_refuses_an_export_of_a_newer_app(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    out = tmp_path / "x.tar.gz"
    await ex.export(_config(fake_ha, data), out, control=sock_dir / "none")
    with tarfile.open(out, "r:gz") as tar:
        handle = tar.extractfile(ex.MANIFEST)
        assert handle is not None
        manifest = json.loads(handle.read())
    manifest["migrations"].append(99991231235959)
    newer = tmp_path / "newer.tar.gz"
    _archive(newer, manifest, {})
    target = tmp_path / "target"
    with pytest.raises(ex.ExportError, match="newer version"):
        ex.restore(newer, target)
    assert not any(target.iterdir())


def test_a_restore_refuses_a_file_without_a_manifest(tmp_path: Path) -> None:
    path = tmp_path / "x.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo("data/hagent.db")
        tar.addfile(info, io.BytesIO(b""))
    with pytest.raises(ex.ExportError, match="no manifest"):
        ex.restore(path, tmp_path / "target")


async def test_a_restore_writes_nothing_outside_the_data_folder(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    out = tmp_path / "x.tar.gz"
    await ex.export(_config(fake_ha, data), out, control=sock_dir / "none")
    with tarfile.open(out, "r:gz") as tar:
        members = [(m, tar.extractfile(m)) for m in tar.getmembers()]
        hostile = tmp_path / "hostile.tar.gz"
        with tarfile.open(hostile, "w:gz") as dst:
            for member, handle in members:
                dst.addfile(member, handle)
            evil = tarfile.TarInfo("data/../../evil.txt")
            evil.size = 4
            dst.addfile(evil, io.BytesIO(b"evil"))
            link = tarfile.TarInfo("data/link")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            dst.addfile(link)
    target = tmp_path / "deep" / "target"
    result = ex.restore(hostile, target)
    assert not (tmp_path / "evil.txt").exists()
    assert not (tmp_path / "deep" / "evil.txt").exists()
    assert not (target / "link").is_symlink()
    assert set(result.skipped) == {"data/../../evil.txt", "data/link"}
    assert (target / "hagent.db").exists()


async def test_a_failed_restore_leaves_the_data_folder_empty(
    fake_ha: FakeHA,
    tmp_path: Path,
    sock_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    load_or_create_secret(data)
    out = tmp_path / "x.tar.gz"
    await ex.export(_config(fake_ha, data), out, control=sock_dir / "none")
    moves: list[str] = []
    original = Path.replace

    def replace(self: Path, target: Any) -> Path:
        moves.append(self.name)
        if self.name == "hagent.db":
            raise OSError(28, "No space left on device")
        return original(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    target = tmp_path / "target"
    with pytest.raises(ex.ExportError, match="No space left"):
        ex.restore(out, target)
    # The database moves last, and the entries that moved go again.
    assert moves[-1] == "hagent.db"
    assert SECRET_FILE in moves
    assert list(target.iterdir()) == []


async def test_a_restore_refuses_a_member_in_its_staging_folder(
    fake_ha: FakeHA, tmp_path: Path, sock_dir: Path
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    out = tmp_path / "x.tar.gz"
    await ex.export(_config(fake_ha, data), out, control=sock_dir / "none")
    with tarfile.open(out, "r:gz") as tar:
        members = [(m, tar.extractfile(m)) for m in tar.getmembers()]
        hostile = tmp_path / "hostile.tar.gz"
        with tarfile.open(hostile, "w:gz") as dst:
            for member, handle in members:
                dst.addfile(member, handle)
            inner = tarfile.TarInfo(f"data/{ex.STAGING}/z")
            inner.size = 1
            dst.addfile(inner, io.BytesIO(b"z"))
    target = tmp_path / "target"
    result = ex.restore(hostile, target)
    assert result.skipped == [f"data/{ex.STAGING}/z"]
    assert not (target / ex.STAGING).exists()
    assert (target / "hagent.db").exists()


async def test_an_export_fails_when_a_backup_starts_during_it(
    fake_ha: FakeHA,
    tmp_path: Path,
    sock_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    sock = sock_dir / "control.sock"
    config = _config(fake_ha, data)
    original = ex._write_tar

    def write_tar(*args: Any) -> int:
        files = original(*args)
        # ``backup_pre`` of an HA backup runs during the copy.
        begin_backup(data, database_files(config))
        return files

    monkeypatch.setattr(ex, "_write_tar", write_tar)
    out = tmp_path / "x.tar.gz"
    async with _app(fake_ha, data, sock) as app:
        with pytest.raises(ex.ExportError, match="HA backup started"):
            await ex.export(config, out, control=sock)
        # ``backup_post`` ends the pause, not the export.
        assert app.commands == ["pause"]
        assert GIT_WRITES.paused
    assert not out.exists()


async def test_an_export_sends_resume_after_a_pause_timeout(
    fake_ha: FakeHA,
    tmp_path: Path,
    sock_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    await _stopped_app(fake_ha, data)
    sent: list[str] = []

    async def send(path: Path, name: str) -> dict[str, Any] | None:
        sent.append(name)
        if name == "pause":
            raise TimeoutError
        return {"ok": True}

    monkeypatch.setattr(ex, "send", send)
    out = tmp_path / "x.tar.gz"
    with pytest.raises(ex.ExportError, match="in time"):
        await ex.export(_config(fake_ha, data), out, control=sock_dir / "c.sock")
    assert sent == ["pause", "resume"]
    assert not out.exists()
