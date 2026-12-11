"""TASK-210.30: the template repository of a new machine agent
(design-machine section 19).

The template tests use a local bare repository over ``file://``. Only the
test switch ``allow_file`` lets a ``file`` URL through; no API path sets it.
The machine is the fake Incus of ``helpers/fake_incus.py``:
``test_machine_incus.py`` runs the setup script in a real machine.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shutil
import socket
import sqlite3
import subprocess
import tarfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from aiohttp import ClientSession
from hagent_app.agents import AgentDefinition
from hagent_app.agents.component import DefinitionChecker
from hagent_app.agents.definition import MachineLimits
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.agents.service import AgentService
from hagent_app.backup import export
from hagent_app.http.server import HttpServer
from hagent_app.machine.allowlist import ForbiddenConfigError
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.limits import effective
from hagent_app.machine.template import (
    MANIFEST,
    TemplateError,
    TemplateGit,
    _clean,
    _Session,
    _ssh_setup,
    check_key,
    check_source,
)
from hagent_app.machine.template_files import (
    AGENT_UNIT,
    DEFAULT_AGENT_OFF,
    ENV,
    SETUP_UNIT,
    TAR,
    FileWrite,
    check_file,
    writes,
)
from hagent_app.manage.writer import ManageWriterComponent as ManageWriter
from hagent_app.skills import store as skill_store
from hagent_app.skills.format import compose_skill
from hagent_app.skills.service import SkillLibrary
from hagent_app.skills.store import SkillSource
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.wait import wait_until
from test_machine_harness import Env, _env, _status

if TYPE_CHECKING:
    from hagent_app.app import AppContext

# A key form with no real key. The marker lines are joined at run time, so
# that the private key check of pre-commit sees no key in this file.
_KIND = "OPENSSH " + "PRIVATE KEY"
KEY = (
    f"-----BEGIN {_KIND}-----\n"
    "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW\n"
    "QyNTUxOQAAACBfakeKeyForTestsOnlyNotARealKeyAtAllxxxxxxxxxxxxxxxxxAAAA\n"
    f"-----END {_KIND}-----"
)
KEY_LINE = "QyNTUxOQAAACBfakeKeyForTestsOnlyNotARealKeyAtAllxxxxxxxxxxxxxxxxxAAAA"
MANIFEST_TEXT = """base = "debian-13"
setup = "setup.sh"
agent = "agent/main.py"

[[ports]]
name = "chat"
mode = "ui"
port = 8080
"""
# The setup script writes a marker. The tests look for it on the host.
SETUP = "#!/bin/sh\ntouch {marker}\n"


@dataclass
class Repo:
    work: Path
    bare: Path
    env: dict[str, str]

    @property
    def url(self) -> str:
        return f"file://{self.bare}"

    def git(self, *args: str, cwd: Path | None = None) -> str:
        done = subprocess.run(  # noqa: S603 - the test git command
            ["git", *args],  # noqa: S607
            cwd=cwd or self.work,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def commit(
        self, files: dict[str, str], message: str = "change", *, force: bool = False
    ) -> str:
        for name, text in files.items():
            path = self.work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            if name.endswith(".sh"):
                path.chmod(0o755)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        self.git("push", "-q", *(["-f"] if force else []), "origin", "HEAD:main")
        return self.git("rev-parse", "HEAD")


def _repo(tmp_path: Path, files: dict[str, str]) -> tuple[Repo, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    work, bare = tmp_path / "work", tmp_path / "template.git"
    work.mkdir()
    repo = Repo(work, bare, env)
    repo.git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    repo.git("init", "-q", "-b", "main")
    repo.git("remote", "add", "origin", str(bare))
    first = repo.commit(files, "first")
    return repo, first


def _files(marker: Path) -> dict[str, str]:
    return {
        MANIFEST: MANIFEST_TEXT,
        "setup.sh": SETUP.format(marker=marker),
        "agent/main.py": "print('hello')\n",
        "README.md": "A template.\n",
    }


def _git(tmp_path: Path, **options: Any) -> TemplateGit:
    return TemplateGit(work_dir=tmp_path / "git-work", allow_file=True, **options)


def _tar_names(data: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        out: dict[str, bytes] = {}
        for member in tar.getmembers():
            if member.isfile():
                handle = tar.extractfile(member)
                assert handle is not None
                out[member.name] = handle.read()
        return out


# ----------------------------------------------------------- the preview


async def test_the_preview_shows_what_the_template_holds(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    repo, first = _repo(tmp_path, _files(marker))
    repo.git("tag", "v1.0.0")
    repo.git("push", "-q", "origin", "v1.0.0")
    repo.git("checkout", "-q", "-b", "dev")
    repo.git("push", "-q", "origin", "dev")

    preview = await _git(tmp_path).preview(repo.url, None)

    data = preview.to_data()
    assert data["ref"] == "main"
    assert data["ref_kind"] == "branch"
    assert data["commit"] == first
    assert data["default_ref"] == "main"
    assert [(r["name"], r["kind"]) for r in data["refs"]] == [
        ("main", "branch"),
        ("dev", "branch"),
        ("v1.0.0", "tag"),
    ]
    assert data["base"] == {"name": "debian-13", "label": "Debian 13"}
    assert data["setup"] == "setup.sh"
    assert data["agent"] == "agent/main.py"
    assert data["ports"] == [{"name": "chat", "mode": "ui", "port": 8080}]
    assert data["files"] == 4
    assert not marker.exists()


async def test_a_template_without_manifest_takes_setup_sh(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {"setup.sh": "#!/bin/sh\n", "x.txt": "x"})
    preview = await _git(tmp_path).preview(repo.url, "main")
    assert preview.manifest.found is False
    assert preview.manifest.setup == "setup.sh"
    assert preview.manifest.agent is None


@pytest.mark.parametrize(
    ("manifest", "code"),
    [
        ('base = "ubuntu-24.04"\n', "base_unknown"),
        ('agent = "missing.py"\n', "manifest_invalid"),
        ('agent = "README.md"\n', "manifest_invalid"),
        ('setup = "../etc/passwd"\n', "manifest_invalid"),
        ("other = 1\n", "manifest_invalid"),
        ('[[ports]]\nname = "x"\nmode = "ui"\nport = 3180\n', "manifest_invalid"),
        ('[[ports]]\nname = "x"\nmode = "ssh"\nport = 8080\n', "manifest_invalid"),
        ("base = \n", "manifest_invalid"),
    ],
)
async def test_a_bad_manifest_is_refused(
    tmp_path: Path, manifest: str, code: str
) -> None:
    repo, _ = _repo(tmp_path, {MANIFEST: manifest, "README.md": "x"})
    with pytest.raises(TemplateError) as found:
        await _git(tmp_path).preview(repo.url, "main")
    assert found.value.code == code


async def test_an_unknown_branch_is_not_found(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {"README.md": "x"})
    with pytest.raises(TemplateError) as found:
        await _git(tmp_path).preview(repo.url, "nope")
    assert found.value.code == "not_found"


# ------------------------------------------------------------- the build


async def test_the_build_takes_the_pinned_commit_and_not_the_new_head(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "ran"
    repo, first = _repo(tmp_path, _files(marker))
    second = repo.commit({"README.md": "A newer template.\n"})
    assert second != first
    out = tmp_path / "t.tar"

    built = await _git(tmp_path).build(repo.url, "main", first, None, out)

    assert built.commit == first
    files = _tar_names(out.read_bytes())
    assert files["README.md"] == b"A template.\n"
    assert set(files) == {MANIFEST, "setup.sh", "agent/main.py", "README.md"}
    assert not marker.exists()


async def test_a_commit_that_the_repository_lost_is_template_moved(
    tmp_path: Path,
) -> None:
    repo, first = _repo(tmp_path, {"README.md": "one\n"})
    # Rewrite main, and let the server forget the first commit.
    repo.git("checkout", "-q", "--orphan", "other")
    repo.commit({"README.md": "two\n"}, force=True)
    repo.git("reflog", "expire", "--expire=now", "--all", cwd=repo.bare)
    repo.git("gc", "-q", "--prune=now", cwd=repo.bare)

    with pytest.raises(TemplateError) as found:
        await _git(tmp_path).build(repo.url, "main", first, None, tmp_path / "t.tar")
    assert found.value.code == "template_moved"
    assert first[:7] in found.value.message


async def test_nothing_of_the_template_runs_on_the_host(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    files = _files(marker)
    # A filter driver name in the attributes: no configuration defines it,
    # so no program runs. A submodule entry is skipped.
    files[".gitattributes"] = "* filter=evil\n"
    repo, _ = _repo(tmp_path, files)
    repo.git(
        "update-index",
        "--add",
        "--cacheinfo",
        f"160000,{repo.git('rev-parse', 'HEAD')},vendor/sub",
    )
    repo.git("commit", "-q", "-m", "submodule")
    repo.git("push", "-q", "origin", "HEAD:main")
    commit = repo.git("rev-parse", "HEAD")
    out = tmp_path / "t.tar"

    preview = await _git(tmp_path).build(repo.url, "main", commit, None, out)

    assert preview.skipped == ("vendor/sub",)
    assert not marker.exists()
    assert (tmp_path / "git-work").is_dir()
    assert list((tmp_path / "git-work").iterdir()) == []


async def test_a_large_template_is_refused(tmp_path: Path) -> None:
    repo, _ = _repo(tmp_path, {"big.bin": os.urandom(256 * 1024).hex()})
    with pytest.raises(TemplateError) as found:
        await _git(tmp_path, max_fetch_bytes=64 * 1024).preview(repo.url, "main")
    assert found.value.code == "too_large"


# --------------------------------------------------------- URLs and keys


@pytest.mark.parametrize(
    "url",
    [
        "file:///srv/template.git",
        "/srv/template.git",
        "ext::sh -c touch% /tmp/x",
        "http://example.com/a.git",
        "git://example.com/a.git",
        "-uhttps://example.com/a.git",
        "https://user:pw@example.com/a.git",
        "https://user@example.com/a.git",
        "https://10.0.0.5/a.git",
        "ssh://git@127.0.0.1/a.git",
        "https://example.com/",
        "",
    ],
)
def test_a_url_of_another_form_is_refused(url: str) -> None:
    with pytest.raises(TemplateError):
        check_source(url)


@pytest.mark.parametrize(
    ("url", "scheme", "host", "port"),
    [
        ("https://github.com/o/r.git", "https", "github.com", 443),
        ("git@github.com:o/r.git", "ssh", "github.com", 22),
        ("ssh://git@git.example.com:2222/o/r.git", "ssh", "git.example.com", 2222),
    ],
)
def test_the_allowed_url_forms(url: str, scheme: str, host: str, port: int) -> None:
    source = check_source(url)
    assert (source.scheme, source.host, source.port) == (scheme, host, port)


def test_a_deploy_key_needs_an_ssh_url_and_a_key_form() -> None:
    ssh = check_source("git@github.com:o/r.git")
    https = check_source("https://github.com/o/r.git")
    assert check_key(KEY, ssh) == KEY + "\n"
    assert check_key(None, https) is None
    for bad, source in (
        (KEY, https),
        ("not a key", ssh),
        (KEY.replace("-----END", "x-----END"), ssh),
        (KEY + "\n$(touch /tmp/x)", ssh),
    ):
        with pytest.raises(TemplateError) as found:
            check_key(bad, source)
        assert found.value.code == "invalid_key"


def test_the_ssh_command_pins_the_address_and_keeps_the_key_private(
    tmp_path: Path,
) -> None:
    source = check_source("git@git.example.com:o/r.git")
    command = _ssh_setup(
        tmp_path, source, "203.0.113.9", KEY + "\n", tmp_path / "known_hosts"
    )
    assert "HostName=203.0.113.9" in command
    assert "HostKeyAlias=git.example.com" in command
    assert "BatchMode=yes" in command
    assert KEY_LINE not in command
    key = tmp_path / "key"
    assert key.read_text() == KEY + "\n"
    assert key.stat().st_mode & 0o777 == 0o600


def test_an_error_text_holds_no_key_and_no_work_folder(tmp_path: Path) -> None:
    session = _Session(
        tmp_path,
        {},
        check_source("git@github.com:o/r.git"),
        (),
        KEY,
    )
    text = _clean(f"git failed: {KEY_LINE} in {tmp_path}/repo.git", session)
    assert KEY_LINE not in text
    assert str(tmp_path) not in text


# ------------------------------------------------- the files of a machine


def test_the_template_writes_pass_the_allowlist_and_no_other_does(
    tmp_path: Path,
) -> None:
    tar = tmp_path / "t.tar"
    items = writes(tar, setup="setup.sh", entry="agent/main.py", commit="a" * 40)
    for item in items:
        check_file(item)
    paths = [i.path for i in items]
    assert {TAR, ENV, SETUP_UNIT, AGENT_UNIT, DEFAULT_AGENT_OFF} <= set(paths)
    env = next(i for i in items if i.path == ENV)
    assert b"HAGENT_TEMPLATE_SETUP='setup.sh'" in env.data
    bad = [
        FileWrite("/etc/passwd", "file", 0o644, b"x"),
        FileWrite(SETUP_UNIT, "file", 0o644, b"[Service]\nExecStart=/bin/evil\n"),
        FileWrite(SETUP_UNIT, "file", 0o755, items[5].data),
        FileWrite(TAR, "file", 0o600, b"inline"),
        FileWrite(ENV, "file", 0o600, b"HAGENT_TEMPLATE_SETUP='$(evil)'\n"),
        FileWrite(
            AGENT_UNIT,
            "file",
            0o644,
            next(i for i in items if i.path == AGENT_UNIT).data + b"ExecStartPre=/x\n",
        ),
        FileWrite(
            "/etc/systemd/system/multi-user.target.wants/hagent-template.service",
            "symlink",
            0o777,
            b"/bin/sh",
        ),
    ]
    for item in bad:
        with pytest.raises(ForbiddenConfigError):
            check_file(item)
    without = writes(tar, setup=None, entry=None, commit="b" * 40)
    assert AGENT_UNIT not in [i.path for i in without]
    assert DEFAULT_AGENT_OFF not in [i.path for i in without]


async def test_a_refused_file_write_sends_no_request(env: Env) -> None:
    assert env.fake is not None
    agent = await env.h.agent(kind="machine")
    await wait_until(lambda: _status(env, agent.id) == "Running")
    machines = env.machine._machines()
    paths = machines.paths(agent.id)
    incus = IncusClient(machines.config)
    env.fake.requests.clear()
    try:
        with pytest.raises(ForbiddenConfigError):
            await incus.write_file(
                paths.machine, paths, FileWrite("/root/.bashrc", "file", 0o644, b"x")
            )
    finally:
        await incus.close()
    assert env.fake.requests == []


# ------------------------------------------------------ the API and AC 1


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True):
        yield item


class _Agents:
    """The parts of the agents component that the create route reads."""

    def __init__(self, service: AgentService) -> None:
        self._service = service

    def service(self) -> AgentService:
        return self._service

    def agent_json(self, agent: Any) -> dict[str, Any]:
        return {"id": agent.id, "name": agent.name}


@dataclass
class Api:
    env: Env
    session: ClientSession
    repo_root: Path
    agents: Any = None

    async def post(self, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        async with self.session.post(path, json=body) as response:
            return response.status, await response.json()

    async def get(self, path: str) -> tuple[int, dict[str, Any]]:
        async with self.session.get(path) as response:
            return response.status, await response.json()


@pytest.fixture
async def api(env: Env, tmp_path: Path) -> AsyncIterator[Api]:
    checker = DefinitionChecker(None)
    checker.kind_checks["machine"] = env.machine.limit_errors
    service = AgentService(env.h.db, env.h.agents._events, checker)
    agents = _Agents(service)
    env.machine.type_budget = lambda: 2.0
    templates = env.machine.templates
    assert templates is not None
    templates.git = _git(tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.machine.routes())
    http.add_routes(env.machine.new_agent_routes(cast("Any", agents)))
    await http.start(cast("AppContext", None))
    try:
        async with ClientSession(f"http://127.0.0.1:{http.port}") as session:
            yield Api(env, session, tmp_path, agents)
    finally:
        await http.stop()


def _machine_definition(**changes: Any) -> dict[str, Any]:
    return definition(kind="machine", name="Energy planner", **changes)


async def test_create_from_a_template_puts_the_pinned_commit_in_the_machine(
    api: Api, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC 1: the machine gets the tree of the commit that the page showed,
    before its first start. The setup script runs in the machine only."""
    caplog.set_level(logging.DEBUG)
    marker = tmp_path / "ran"
    repo, first = _repo(_sub(tmp_path, "r"), _files(marker))
    status, preview = await api.post(
        "/api/machine/template/check", {"url": repo.url, "ref": "main"}
    )
    assert status == 200, preview
    assert preview["commit"] == first
    # The branch moves after the check.
    repo.commit({"README.md": "newer\n"})

    status, body = await api.post(
        "/api/machine/agents",
        {
            "definition": _machine_definition(),
            "template": {"url": repo.url, "ref": "main", "commit": first},
        },
    )
    assert status == 201, body
    agent_id = body["id"]
    env = api.env
    assert env.fake is not None
    await wait_until(lambda: _status(env, agent_id) == "Running")
    name = machine_name(env.machine._machines().config, agent_id)
    files = env.fake.files[name]
    # Each write came before the first start.
    assert env.fake.running_writes == 0
    kind, mode, data = files[TAR]
    assert (kind, mode) == ("file", "0600")
    tree = _tar_names(data)
    assert tree["README.md"] == b"A template.\n"
    assert b"HAGENT_TEMPLATE_COMMIT='" + first.encode() in files[ENV][2]
    assert files[AGENT_UNIT][0] == "file"
    assert DEFAULT_AGENT_OFF in files
    assert not marker.exists()
    # The record shows the template; the staged file is gone.
    status, found = await api.get(f"/api/agents/{agent_id}/machine/template")
    assert status == 200
    assert found["template"]["commit"] == first
    assert found["template"]["state"] == "applied"
    assert found["template"]["deploy_key"] is False
    templates = env.machine.templates
    assert templates is not None
    assert not templates.tar_path(agent_id).exists()


def _sub(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir()
    return path


async def test_the_create_fails_when_the_shown_commit_is_gone(
    api: Api, tmp_path: Path
) -> None:
    repo, first = _repo(_sub(tmp_path, "r"), {"README.md": "one\n"})
    repo.git("checkout", "-q", "--orphan", "other")
    repo.commit({"README.md": "two\n"}, force=True)
    repo.git("reflog", "expire", "--expire=now", "--all", cwd=repo.bare)
    repo.git("gc", "-q", "--prune=now", cwd=repo.bare)

    status, body = await api.post(
        "/api/machine/agents",
        {
            "definition": _machine_definition(),
            "template": {"url": repo.url, "ref": "main", "commit": first},
        },
    )
    assert status == 409
    assert body["error"]["code"] == "template_moved"
    assert await api.env.h.agents.list_agents() == []
    templates = api.env.machine.templates
    assert templates is not None
    folder = templates.tar_path("x").parent
    assert not folder.exists() or list(folder.iterdir()) == []


async def test_a_file_url_is_refused_by_the_api_without_the_test_switch(
    api: Api,
) -> None:
    templates = api.env.machine.templates
    assert templates is not None
    templates.git = TemplateGit(work_dir=api.repo_root / "w")
    status, body = await api.post(
        "/api/machine/template/check", {"url": "file:///srv/t.git"}
    )
    assert status == 422
    assert body["error"]["code"] == "invalid_url"


async def test_the_deploy_key_is_stored_and_never_shown(
    api: Api, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The key goes into its own table. No answer, no log line, no file of
    the machine and no file of /hagent holds it. The delete removes it."""
    caplog.set_level(logging.DEBUG)
    env = api.env
    agent = await env.h.agent(kind="machine")
    preview = await env.machine.templates.git.preview(  # type: ignore[union-attr]
        _repo(_sub(tmp_path, "r"), {"README.md": "x"})[0].url, "main"
    )
    await env.h.db.run(lambda c: _insert(c, agent.id, preview, KEY + "\n"))
    status, found = await api.get(f"/api/agents/{agent.id}/machine/template")
    assert status == 200
    assert found["template"]["deploy_key"] is True
    assert KEY_LINE not in json.dumps(found)
    await wait_until(lambda: _status(env, agent.id) == "Running")
    assert KEY_LINE not in caplog.text
    assert env.fake is not None
    for _method, _path, body in env.fake.requests:
        assert KEY_LINE not in json.dumps(body)
    for name, files in env.fake.files.items():
        del name
        assert all(KEY_LINE.encode() not in data for _k, _m, data in files.values())
    meta = env.root / "meta"
    for path in meta.rglob("*"):
        if path.is_file():
            assert KEY_LINE not in path.read_text(errors="replace")

    await env.h.agents.delete(agent.id, "delete")
    await wait_until(lambda: _status(env, agent.id) is None)
    for _ in range(400):
        if await _key_rows(env) == 0:
            break
        await asyncio.sleep(0.01)
    assert await _key_rows(env) == 0


def _insert(conn: sqlite3.Connection, agent_id: str, preview: Any, key: str) -> None:
    from hagent_app.machine.templates import insert  # noqa: PLC0415

    conn.execute("BEGIN")
    insert(conn, agent_id, preview, key)
    conn.execute("COMMIT")


async def _key_rows(env: Env) -> int:
    return int(
        await env.h.db.run(
            lambda c: c.execute(
                "SELECT COUNT(*) FROM machine_template_keys"
            ).fetchone()[0]
        )
    )


def test_the_export_drops_the_deploy_keys(tmp_path: Path) -> None:
    database = tmp_path / "copy.db"
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE app_settings (key TEXT, value TEXT)")
        conn.execute("CREATE TABLE machine_template_keys (agent_id TEXT, key TEXT)")
        conn.execute("INSERT INTO machine_template_keys VALUES ('a', ?)", (KEY,))
    export._drop_keys(database)
    with sqlite3.connect(database) as conn:
        rows = conn.execute("SELECT COUNT(*) FROM machine_template_keys").fetchone()
    assert rows[0] == 0
    assert KEY_LINE.encode() not in database.read_bytes()


# ------------------------------------------------------- limits (AC 3)


async def test_limits_set_at_creation_apply_to_the_machine(api: Api) -> None:
    status, body = await api.post(
        "/api/machine/agents",
        {
            "definition": _machine_definition(
                machine={"limits": {"memory_mib": 512, "cpus": 0.5, "disk_gib": 4}},
                budget={"daily_usd": 0.25},
            ),
            "template": None,
        },
    )
    assert status == 201, body
    env = api.env
    assert env.fake is not None
    agent_id = body["id"]
    await wait_until(lambda: _status(env, agent_id) == "Running")
    machines = env.machine._machines()
    found = env.fake.instances[machine_name(machines.config, agent_id)]
    assert found["config"]["limits.memory"] == "512MiB"
    assert found["config"]["limits.cpu.allowance"] == "50ms/100ms"
    size = machines.config.root_size_bytes(disk_gib=4)
    assert found["devices"]["root"]["size"] == f"{size}B"

    # A later change of the limits applies to the machine that runs.
    agent = await env.h.agents.get(agent_id)
    data = agent.definition.to_data()
    data["machine"]["limits"] = {"memory_mib": 768, "cpus": None, "disk_gib": None}
    await env.h.agents.update(agent_id, AgentDefinition.from_json(json.dumps(data)))
    await wait_until(lambda: found["config"]["limits.memory"] == "768MiB")
    assert found["config"]["limits.cpu.allowance"] == "100ms/100ms"
    default = machines.config.root_size_bytes()
    assert found["devices"]["root"]["size"] == f"{default}B"


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"machine": {"limits": {"memory_mib": 4096}}}, "memory_mib"),
        ({"machine": {"limits": {"cpus": 2}}}, "cpus"),
        ({"machine": {"limits": {"disk_gib": 50}}}, "disk_gib"),
        ({"budget": {"daily_usd": 5}}, "daily_usd"),
    ],
)
async def test_limits_above_the_settings_are_refused_by_the_app(
    api: Api, changes: dict[str, Any], field: str
) -> None:
    status, body = await api.post(
        "/api/machine/agents",
        {"definition": _machine_definition(**changes), "template": None},
    )
    assert status == 422, body
    details = json.dumps(body)
    assert "limit_above_setting" in details
    assert field in details
    assert await api.env.h.agents.list_agents() == []


async def test_the_defaults_of_a_new_machine_agent(api: Api) -> None:
    status, body = await api.get("/api/machine/new")
    assert status == 200
    assert body["limits"]["memory_mib"] == 1024
    assert body["limits"]["cpus"] == 1
    assert body["limits"]["disk_gib"] == 10
    assert body["limits"]["max"]["daily_usd"] == 2.0
    assert body["skills"] == []


def test_the_manage_tools_cannot_set_the_limits() -> None:
    with pytest.raises(StoreError) as found:
        ManageWriter._keep_limits(MachineLimits(), MachineLimits(memory_mib=512))
    assert found.value.code == "person_only_field"
    ManageWriter._keep_limits(MachineLimits(cpus=0.5), MachineLimits(cpus=0.5))


def test_a_kind_without_machine_fields_takes_no_limits() -> None:
    data = definition(machine={"limits": {"memory_mib": 512}})
    with pytest.raises(ValueError, match=r"machine\.limits"):
        AgentDefinition.from_json(json.dumps(data))


# -------------------------------------------------------- skills (AC 4)


async def test_the_default_skills_reach_hagent_skills(api: Api) -> None:
    env = api.env
    library = SkillLibrary(env.h.db)
    assert env.machine._metadata is not None
    env.machine._metadata._skills = lambda: library
    env.machine._skills = lambda: library
    doc = compose_skill("energy-tariffs", "Reads tariffs.", "Plan cheap runs.")
    await env.h.db.run(
        lambda c: skill_store.create_skill(
            c, doc, owner_agent_id=None, source=SkillSource("operator"), author=None
        )
    )
    env.machine.default_skills = lambda: ("energy-tariffs", "not-installed")

    status, new = await api.get("/api/machine/new")
    assert status == 200
    assert [s["name"] for s in new["skills"]] == ["energy-tariffs"]

    status, body = await api.post(
        "/api/machine/agents", {"definition": _machine_definition()}
    )
    assert status == 201, body
    agent = await env.h.agents.get(body["id"])
    assert [s.name for s in agent.definition.skills] == ["energy-tariffs"]
    await wait_until(lambda: _status(env, agent.id) == "Running")
    skill = env.root / "meta" / f"hagent-{agent.id}" / "skills" / "energy-tariffs"
    await wait_until((skill / "SKILL.md").exists)
    assert "Plan cheap runs." in (skill / "SKILL.md").read_text()


# ------------------------------------------- review fixes (I6, I7, N2)


async def test_the_budget_is_checked_at_each_save(api: Api) -> None:
    """Review N2: an update cannot set a daily budget above the budget of all
    machine agents, as the create cannot."""
    status, body = await api.post(
        "/api/machine/agents",
        {"definition": _machine_definition(), "template": None},
    )
    assert status == 201, body
    service = api.agents.service()
    agent = await service.get(body["id"])
    data = agent.definition.to_data()
    data["budget"] = {**data["budget"], "daily_usd": 5}
    with pytest.raises(DefinitionInvalidError) as found:
        await service.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    assert "limit_above_setting" in json.dumps(found.value.details)
    data["budget"]["daily_usd"] = 1.5
    await service.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


def test_a_lowered_setting_clamps_the_limits_of_a_saved_definition() -> None:
    """Review I7 M2: the operator lowers a setting after the save of a
    definition; the machine gets the setting."""
    config = MachineConfig(memory_mib=512, cpu_percent=50, disk_gib=4)
    limits = MachineLimits(memory_mib=768, cpus=1, disk_gib=8)
    found = effective(config, limits)
    assert (found.memory_mib, found.cpu_percent, found.disk_gib) == (512, 50, 4)


async def test_the_https_fetch_pins_the_checked_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review I7 M1: git connects to the address that the check resolved,
    not to a new answer of DNS."""
    calls = tmp_path / "calls"
    fake = tmp_path / "git"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {calls}\nexit 1\n')
    fake.chmod(0o755)

    async def resolve(host: str, port: int, **_: object) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("81.2.70.1", port))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    git = TemplateGit(work_dir=tmp_path / "work", git=str(fake))
    with pytest.raises(TemplateError):
        await git.preview("https://git.example.org/o/r.git", "main")
    assert "http.curloptResolve=git.example.org:443:81.2.70.1" in (
        calls.read_text().splitlines()
    )


def _bad_commit(repo: Repo) -> str:
    """A commit with no e-mail address: fsck refuses it."""
    tree = repo.git("rev-parse", "HEAD^{tree}")
    bad = f"tree {tree}\nauthor nobody 0 +0000\ncommitter nobody 0 +0000\n\nbad\n"
    return (
        subprocess.run(  # noqa: S603 - the test git command
            [  # noqa: S607
                "git",
                "--git-dir",
                str(repo.bare),
                "hash-object",
                "-t",
                "commit",
                "-w",
                "--literally",
                "--stdin",
            ],
            input=bad.encode(),
            env=repo.env,
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .strip()
    )


async def test_a_fetch_checks_each_object(tmp_path: Path) -> None:
    """Review I7 M7: ``transfer.fsckObjects`` refuses a bad object."""
    repo, _ = _repo(tmp_path, {"README.md": "x\n"})
    commit = _bad_commit(repo)
    repo.git("--git-dir", str(repo.bare), "update-ref", "refs/heads/main", commit)
    with pytest.raises(TemplateError) as found:
        await _git(tmp_path).preview(repo.url, "main")
    assert found.value.code == "git_failed"
    assert "fsck" in found.value.message.lower()


async def test_the_tar_file_has_a_size_limit(tmp_path: Path) -> None:
    """Review I7 M10: the build stops at the size limit of the tar file."""
    repo, first = _repo(tmp_path, {"big.txt": "x" * 200_000})
    git = _git(tmp_path)
    git.max_tar_bytes = 64 * 1024
    with pytest.raises(TemplateError) as found:
        await git.build(repo.url, "main", first, None, tmp_path / "t.tar")
    assert found.value.code == "too_large"


async def test_a_running_machine_gets_no_template_files(
    api: Api, tmp_path: Path
) -> None:
    """Review I7 M15: the template step writes into a stopped machine only."""
    env = api.env
    assert env.fake is not None
    agent = await env.h.agent(kind="machine")
    await wait_until(lambda: _status(env, agent.id) == "Running")
    preview = await env.machine.templates.git.preview(  # type: ignore[union-attr]
        _repo(_sub(tmp_path, "r"), {"README.md": "x"})[0].url, "main"
    )
    await env.h.db.run(lambda c: _insert(c, agent.id, preview, KEY + "\n"))
    tar = env.machine.templates.tar_path(agent.id)  # type: ignore[union-attr]
    tar.parent.mkdir(parents=True, exist_ok=True)
    tar.write_bytes(b"")
    before = env.fake.running_writes
    await env.machine._apply_template(agent.id)
    assert env.fake.running_writes == before
    record = await env.machine.templates.record(agent.id)  # type: ignore[union-attr]
    assert record is not None
    assert record.state == "staged"


async def test_a_rebuild_does_not_wait_for_the_checks_of_the_page(
    tmp_path: Path,
) -> None:
    """Review I6: the rebuild of a lost tar file runs under the lock of its
    agent. Checks of the page that hold each slot do not stop it."""
    from hagent_app.machine.templates import (  # noqa: PLC0415
        MAX_RUNNING,
        TemplateRecord,
        Templates,
    )

    repo, first = _repo(tmp_path, {"README.md": "x"})
    templates = Templates(cast("Any", None), tmp_path / "staging", _git(tmp_path))
    for _ in range(MAX_RUNNING):
        await templates._running.acquire()
    record = cast(
        "TemplateRecord",
        type(
            "R",
            (),
            {
                "agent_id": "a1",
                "url": repo.url,
                "ref": "main",
                "commit": first,
                "ref_kind": "branch",
            },
        )(),
    )

    class _Db:
        async def run(self, fn: Any) -> Any:
            return None

    templates._db = cast("Any", _Db())
    tar = tmp_path / "staging" / "a1.tar"
    async with asyncio.timeout(30):
        await templates._rebuild(record, tar)
    assert tar.stat().st_size > 0


async def test_the_whole_check_has_one_time_limit(tmp_path: Path) -> None:
    """Review I6: the time limit holds for the whole check, not for each
    git command."""
    real = shutil.which("git")
    assert real is not None
    fake = tmp_path / "git"
    # Each command takes 0.3 s, below the limit of 1 s; the check runs
    # more than three of them.
    fake.write_text(f'#!/bin/sh\nsleep 0.3\nexec {real} "$@"\n')
    fake.chmod(0o755)
    git = TemplateGit(
        work_dir=tmp_path / "work", allow_file=True, git=str(fake), timeout=1.0
    )
    repo, _ = _repo(tmp_path, {"README.md": "x"})
    with pytest.raises(TemplateError) as found:
        await git.preview(repo.url, "main")
    assert found.value.code == "timeout"
