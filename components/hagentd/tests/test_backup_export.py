"""The export and restore of the agent state (TASK-209.3).

The main test runs the app with two machine agents, exports its data folder
while it runs, restores the export into an empty folder and starts the app on
that folder. Each agent comes back with its definition, its version history
and the settings.
"""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import os
import re
import sqlite3
import stat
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
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.link.secret import SECRET_FILE, load_or_create_secret
from hagent_app.settings import SettingsComponent
from hagent_app.skills.component import _IMPORTS_DIR
from hagent_app.storage import connect, migrate
from helpers.agents import definition
from helpers.fake_ha import FakeHA

API_KEY = "sk-export-test-0123456789abcdefghij"  # a test value, not a key
OPTIONS_KEY = "sk-options-test-0123456789abcdefgh"
SETTING = "machine.daily_budget_usd"
OLD_TREE = Path("agents") / "a1" / "tree" / "state"
# The derived folders of the removed code harness (TASK-255.4). The data
# folder of an updated install can still hold them.
OLD_FOLDERS = ("workspaces", "envs", "uv-cache", "tool-output")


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
    commands: list[str]

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def create(self, **changes: Any) -> dict[str, Any]:
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(**changes)}
        )
        assert status == 201, data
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
        return data  # type: ignore[no-any-return]


@asynccontextmanager
async def _app(
    fake_ha: FakeHA, data: Path, sock: Path | None = None
) -> AsyncIterator[Running]:
    """The app with the settings, agents and HTTP components, and
    the backup component when ``sock`` is set."""
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events)
    http.add_routes(agents.routes())
    commands: list[str] = []
    components: list[Any] = [settings, agents, http]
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
            yield Running(session, f"http://127.0.0.1:{http.port}", ctx, commands)
    finally:
        await app.stop()
        GIT_WRITES.resume()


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
    agents: list[dict[str, Any]]
    versions: list[tuple[Any, ...]]
    settings: dict[str, Any]
    installation_id: str
    secret: str


async def _fill(old: Running, data: Path) -> Before:
    """Two machine agents with three and two versions, a setting, a provider
    key, a folder of an older release and left-out files."""
    status, _ = await old.call("PATCH", "/api/settings", {SETTING: 3.5})
    assert status == 200
    status, _ = await old.call("PUT", "/api/settings/keys/openai", {"key": API_KEY})
    assert status == 200
    heating = await old.create(name="Heating")
    heating = await old.put(heating, instructions="Keep the rooms at 20 °C.")
    heating = await old.put(heating, operator_instructions="Never above 60 °C.")
    lights = await old.create(name="Lights")
    lights = await old.put(lights, instructions="Turn off at night.")
    # An entry that this release does not know comes along: here the tree of
    # a code agent of an older release, with a link to a path outside the
    # data folder.
    tree = data / OLD_TREE
    tree.mkdir(parents=True)
    (tree / "notes.md").write_text("Boiler serviced.\n")
    (tree / "escape").symlink_to("/etc/passwd")
    secret = load_or_create_secret(data)
    for name in OLD_FOLDERS:
        (data / name).mkdir(exist_ok=True)
        (data / name / "file.txt").write_text("left out")
    (data / "options.json").write_text(
        json.dumps({"providers": {"openai_api_key": OPTIONS_KEY}})
    )
    _, settings = await old.call("GET", "/api/settings")
    assert settings["keys"]["openai"]["source"] == "settings"
    return Before(
        [heating, lights],
        await _versions(old.ctx),
        settings,
        old.ctx.installation_id,
        secret,
    )


def _check_file(archive: Path, data: Path, fake_ha: FakeHA) -> None:
    """The file: private, without the left-out entries and without secrets."""
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    members = _members(archive)
    names = {m.name for m in members}
    assert members[0].name == ex.MANIFEST
    assert "data/hagent.db" in names
    assert f"data/{SECRET_FILE}" in names
    for name in names:
        assert not re.search(r"-(wal|shm|journal)$", name), name
        top = name.split("/")[1] if name.startswith("data/") else None
        assert top not in ex.LEFT_OUT, name
    raw = gzip.decompress(archive.read_bytes())
    for value in (API_KEY, OPTIONS_KEY, fake_ha.token):
        assert value.encode() not in raw
    # A file keeps its numeric owner.
    notes = next(m for m in members if m.name.endswith("state/notes.md"))
    assert notes.uid == os.getuid()
    # No snapshot is left in the old data folder.
    assert not list(data.rglob("*.snapshot"))
    assert not list(data.rglob("*.tmp"))


async def _check_back(back: Running, before: Before, data: Path) -> None:
    assert back.ctx.installation_id == before.installation_id
    for agent in before.agents:
        status, found = await back.call("GET", f"/api/agents/{agent['id']}")
        assert status == 200
        assert found["definition"] == agent["definition"]
        assert found["version"] == agent["version"]
    assert await _versions(back.ctx) == before.versions
    tree = data / OLD_TREE
    assert (tree / "notes.md").read_text() == "Boiler serviced.\n"
    assert not (tree / "escape").is_symlink()
    _, settings = await back.call("GET", "/api/settings")
    assert settings["settings"] == before.settings["settings"]
    assert settings["settings"][SETTING] == 3.5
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
    # The export of a stopped app runs without the env file.
    monkeypatch.delenv("HAGENT_HA_URL", raising=False)
    monkeypatch.delenv("HAGENT_HA_TOKEN", raising=False)
    archive = tmp_path / "out" / "export.tar.gz"
    async with _app(fake_ha, data, sock) as old:
        before = await _fill(old, data)
        assert await _cli("export", "--output", str(archive)) == 0
        # The export paused the git writes of the running app, and resumed.
        # First it asked if the app uses this data folder.
        assert [c.split()[0] for c in old.commands] == ["check", "pause", "resume"]
        assert not GIT_WRITES.paused
    _check_file(archive, data, fake_ha)

    assert await _cli("restore", str(archive), "--data-dir", str(new)) == 0
    assert stat.S_IMODE(new.stat().st_mode) == 0o700
    assert (new / SECRET_FILE).read_text() == before.secret
    assert not (new / "options.json").exists()
    assert not [name for name in OLD_FOLDERS if (new / name).exists()]
    async with _app(fake_ha, new) as back:
        await _check_back(back, before, new)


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


def test_the_export_leaves_out_the_derived_folders() -> None:
    assert {*OLD_FOLDERS, _IMPORTS_DIR, "radio", "backup", "backup-token"} <= set(
        ex.LEFT_OUT
    )


# A text column with one of these words in its name can hold a secret.
_SECRET_WORDS = {
    "auth",
    "credential",
    "hash",
    "key",
    "keys",
    "p256dh",
    "password",
    "private",
    "secret",
    "token",
}
# The names in them are no secret, or a test of its own covers the table
# (``app_settings``). Add a column here only when a copy of it opens nothing.
_NO_SECRET = {
    "agents.builtin_key",
    "app_info.key",
    "app_settings.key",
    "app_settings_history.keys_after",
    "app_settings_history.keys_before",
    "approval_requests_backup.dedupe_key",
    "code_settings_backup.key",
    "harness_settings_backup.key",
    "invocation_records.source_key",
    "invocations.queue_key",
    "invocations.result_key",
    "invocations.source_key",
    "machine_header_links.key",
    "machine_inbox.item_key",
    "machine_inbox.merge_key",
    "machine_legacy_models.model_key",
    "machine_messages.message_key",
    "managed_devices.key",
    "managed_inputs.key",
    "managed_outputs.key",
    "output_writes.key",
    "pipeline_settings_backup.key",
    "settings_backup_task159.key",
}


def test_the_export_leaves_out_each_column_with_a_secret(tmp_path: Path) -> None:
    """A new column with such a name needs a decision: ``_drop_keys`` removes its
    rows, or ``_NO_SECRET`` names it."""
    path = tmp_path / "x.db"
    conn = connect(path)
    migrate(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA ignore_check_constraints = ON")
    marks: dict[str, str] = {}
    tables = "SELECT name FROM sqlite_schema WHERE type = 'table'"
    for (table,) in conn.execute(tables).fetchall():
        columns = conn.execute(f"PRAGMA table_info({table})").fetchall()
        found = {
            c["name"]: f"mark-{table}-{c['name']}-end"
            for c in columns
            if c["type"] == "TEXT"
            and _SECRET_WORDS & set(c["name"].split("_"))
            and c["name"] != "row_key"  # the key of a row in a backup of a migration
            and f"{table}.{c['name']}" not in _NO_SECRET
        }
        if not found:
            continue
        marks |= {f"{table}.{name}": mark for name, mark in found.items()}
        values = [
            found.get(c["name"], "x" if c["type"] == "TEXT" else 1) for c in columns
        ]
        places = ", ".join("?" * len(values))
        with conn:
            conn.execute(f"INSERT INTO {table} VALUES ({places})", values)  # noqa: S608
    conn.close()
    assert "machine_port_optins.secret_key" in marks
    raw = path.read_bytes()
    assert all(m.encode() in raw for m in marks.values())
    ex._drop_keys(path)
    raw = path.read_bytes()
    assert [name for name, m in marks.items() if m.encode() in raw] == []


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
    assert [s.split()[0] for s in sent] == ["check", "pause", "resume"]
    assert not out.exists()
