"""The review fixes of TASK-210.30: I1 (the archive ignores the attributes
of the repository), I2 (no clone folder stays after a kill), I3 (the rows
go with the agent; the key goes at "applied") and I4 (one known hosts file
and the fingerprint at first use). ``test_git_limits.py`` holds B1 and I5.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import socket
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.machine.template import (
    TemplateError,
    TemplateGit,
    _host_key,
    _Session,
    _ssh_setup,
    check_source,
    fingerprint,
    host_alias,
)
from hagent_app.machine.templates import deploy_key, insert, mark
from hagent_app.skills import fetch
from hagent_app.skills.fetch import CLONE_PREFIX, remove_stale_folders
from hagent_app.storage.database import Database
from test_machine_template import KEY, _git, _repo, _tar_names

# ------------------------------------------------------------- I1


async def test_the_archive_ignores_the_attributes_of_the_repository(
    tmp_path: Path,
) -> None:
    """``export-ignore``, ``export-subst``, line ends and ``ident`` do not
    change the tar: it holds exactly the blobs that the check showed."""
    files = {
        ".gitattributes": (
            "setup.sh export-ignore\nv.txt export-subst\n* text eol=crlf\n"
            "id.txt ident\n"
        ),
        "setup.sh": "#!/bin/sh\necho hello\n",
        "v.txt": "commit $Format:%H$\n",
        "id.txt": "$Id$\n",
        "README.md": "one\ntwo\n",
    }
    repo, commit = _repo(tmp_path, files)
    out = tmp_path / "t.tar"
    await _git(tmp_path).build(repo.url, "main", commit, None, out)
    found = _tar_names(out.read_bytes())
    assert set(found) == set(files)
    for name, text in files.items():
        assert found[name] == text.encode(), name


# ------------------------------------------------------------- I2


def test_a_clone_folder_of_a_killed_app_goes_at_start(tmp_path: Path) -> None:
    work = tmp_path / "machine-templates-git"
    stale = work / f"{CLONE_PREFIX}abc123"
    stale.mkdir(parents=True)
    (stale / "key").write_text(KEY)
    other = work / "keep-me"
    other.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("x")
    (work / f"{CLONE_PREFIX}link").symlink_to(outside)
    assert remove_stale_folders(work) == 1
    assert not stale.exists()
    assert other.is_dir()
    assert (outside / "file").exists()
    assert remove_stale_folders(tmp_path / "missing") == 0


def test_the_backup_leaves_out_the_template_work_folder() -> None:
    config = Path(__file__).parents[2] / "hagent" / "config.yaml"
    text = config.read_text()
    assert '"*/machine-templates-git"' in text
    assert '"*/machine-templates-git/*"' in text


# ------------------------------------------------------------- I3


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = await Database.open(tmp_path / "hagent.db")
    try:
        yield database
    finally:
        await database.close()


async def _agent_with_template(tmp_path: Path, database: Database) -> str:
    preview = await _git(tmp_path).preview(
        _repo(_made(tmp_path / "r"), {"README.md": "x"})[0].url, "main"
    )

    def run(conn: sqlite3.Connection) -> str:
        conn.execute(
            "INSERT INTO agents (id, name, current_version, created_at, updated_at)"
            " VALUES ('a1', 'One', 1, '2026-12-11', '2026-12-11')"
        )
        insert(conn, "a1", preview, KEY + "\n")
        return "a1"

    return await database.run(run)


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608


@pytest.mark.parametrize(
    "delete",
    [
        "UPDATE agents SET enabled = 0, deleted_at = '2026-12-11' WHERE id = 'a1'",
        "DELETE FROM agents WHERE id = 'a1'",
    ],
    ids=["soft", "hard"],
)
async def test_the_agent_delete_deletes_the_template_rows(
    tmp_path: Path, db: Database, delete: str
) -> None:
    """The rows go with the agent, also when no machine harness runs: the
    soft delete of the app (a trigger) and a hard delete (the foreign
    keys)."""
    await _agent_with_template(tmp_path, db)
    await db.run(lambda c: c.execute(delete))
    assert await db.run(lambda c: _count(c, "machine_templates")) == 0
    assert await db.run(lambda c: _count(c, "machine_template_keys")) == 0


async def test_an_update_of_a_live_agent_keeps_the_template_rows(
    tmp_path: Path, db: Database
) -> None:
    await _agent_with_template(tmp_path, db)
    await db.run(lambda c: c.execute("UPDATE agents SET name = 'Two'"))
    assert await db.run(lambda c: _count(c, "machine_template_keys")) == 1


async def test_the_key_goes_when_the_machine_has_its_files(
    tmp_path: Path, db: Database
) -> None:
    database = db
    await _agent_with_template(tmp_path, database)
    await database.run(lambda c: mark(c, "a1", "staged", "a failed write"))
    assert await database.run(lambda c: deploy_key(c, "a1")) == KEY + "\n"
    await database.run(lambda c: mark(c, "a1", "applied", None))
    assert await database.run(lambda c: deploy_key(c, "a1")) is None
    assert await database.run(lambda c: _count(c, "machine_templates")) == 1


# ------------------------------------------------------------- I4

HOST_KEY = base64.b64encode(b"\0\0\0\x0bssh-ed25519" + bytes(range(36))).decode()


def test_the_ssh_command_keeps_one_known_hosts_file(tmp_path: Path) -> None:
    known = tmp_path / "data" / "machine-templates-known_hosts"
    source = check_source("ssh://git@git.example.com:2222/o/r.git")
    command = _ssh_setup(tmp_path, source, "203.0.113.9", None, known)
    assert f"UserKnownHostsFile={known}" in command
    assert "HostKeyAlias=[git.example.com]:2222" in command
    assert "StrictHostKeyChecking=accept-new" in command
    assert known.exists()
    assert host_alias(check_source("git@git.example.com:o/r.git")) == (
        "git.example.com"
    )


def test_the_preview_shows_the_fingerprint_at_first_use(tmp_path: Path) -> None:
    known = tmp_path / "known_hosts"
    source = check_source("git@git.example.com:o/r.git")
    known.write_text(f"git.example.com ssh-ed25519 {HOST_KEY}\n")
    digest = hashlib.sha256(base64.b64decode(HOST_KEY)).digest()
    expected = "SHA256:" + base64.b64encode(digest).decode().rstrip("=")
    assert fingerprint(HOST_KEY) == expected

    first = _Session(tmp_path, {}, source, (), None, known, ())
    found = _host_key(first)
    assert found is not None
    assert found.first_use is True
    assert found.fingerprint == expected
    assert found.to_data()["type"] == "ssh-ed25519"

    later = _Session(
        tmp_path, {}, source, (), None, known, (("ssh-ed25519", HOST_KEY),)
    )
    again = _host_key(later)
    assert again is not None
    assert again.first_use is False
    https = _Session(tmp_path, {}, check_source("https://example.org/r.git"), (), None)
    assert _host_key(https) is None


async def test_a_changed_host_key_fails_the_check(tmp_path: Path) -> None:
    fake = tmp_path / "git"
    fake.write_text(
        "#!/bin/sh\n"
        "echo '@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@' >&2\n"
        "echo '@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @' >&2\n"
        "echo 'Host key verification failed.' >&2\n"
        "exit 128\n"
    )
    fake.chmod(0o755)
    git = TemplateGit(
        work_dir=tmp_path / "work",
        known_hosts=tmp_path / "known_hosts",
        allow_private=True,
        git=str(fake),
    )
    with pytest.raises(TemplateError) as found:
        await git.preview("git@localhost:o/r.git", "main")
    assert found.value.code == "host_key_changed"
    assert "localhost" in found.value.message


def _made(path: Path) -> Path:
    path.mkdir()
    return path


# ------------------------------------------------------------- N3

ROUTES = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\n"
    "eth0\t00000000\t0104A8C0\t0003\t0\t0\t100\t00000000\t0\n"
    "eth0\t0004A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\n"
    "eth1\t00450251\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\n"
)
ADDRESSES = (
    "00000000000000000000000000000001 01 80 10 80       lo\n"
    "2a0104f8000100020000000000000005 02 40 00 00     eth0\n"
    "fe80000000000000349518fffe84a5d6 02 40 20 80     eth0\n"
)


@pytest.fixture
def host_networks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    routes, addresses = tmp_path / "route", tmp_path / "if_inet6"
    routes.write_text(ROUTES)
    addresses.write_text(ADDRESSES)
    monkeypatch.setattr(fetch, "ROUTES_V4", routes)
    monkeypatch.setattr(fetch, "ADDRESSES_V6", addresses)
    monkeypatch.setattr(fetch, "_local_cache", (-1e9, ()))


def test_the_networks_of_the_host_are_read_from_the_kernel_files() -> None:
    v4 = [str(n) for n in fetch.parse_routes_v4(ROUTES)]
    assert v4 == ["192.168.4.0/24", "81.2.69.0/24"]
    v6 = [str(n) for n in fetch.parse_addresses_v6(ADDRESSES)]
    assert "2a01:4f8:1:2::/64" in v6


@pytest.mark.usefixtures("host_networks")
@pytest.mark.parametrize(
    "address", ["81.2.69.20", "2a01:4f8:1:2::77", "::ffff:81.2.69.20"]
)
def test_an_address_in_a_network_of_the_host_is_refused(address: str) -> None:
    """Review N3: a home device with a global address is not reachable by a
    template or a skill import."""
    with pytest.raises(fetch.FetchError) as found:
        fetch.check_address(address)
    assert found.value.code == "address_refused"
    assert "network of this host" in found.value.message


@pytest.mark.usefixtures("host_networks")
def test_other_public_addresses_stay_allowed() -> None:
    assert [str(n) for n in fetch.local_networks()] == [
        "81.2.69.0/24",
        "2a01:4f8:1:2::/64",
    ]
    fetch.check_address("81.2.70.1")
    fetch.check_address("2a01:4f8:1:3::1")


@pytest.mark.usefixtures("host_networks")
async def test_a_template_host_in_a_network_of_the_host_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name of the template host resolves to an address of the home
    network: the check stops before git runs."""
    fake = tmp_path / "git"
    fake.write_text(f"#!/bin/sh\ntouch {tmp_path / 'ran'}\nexit 1\n")
    fake.chmod(0o755)

    async def resolve(host: str, port: int, **_: object) -> list[Any]:
        address = ("2a01:4f8:1:2::77", port, 0, 0)
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", address)]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    git = TemplateGit(work_dir=tmp_path / "work", git=str(fake))
    with pytest.raises(TemplateError) as found:
        await git.preview("https://git.example.org/o/r.git", "main")
    assert found.value.code == "address_refused"
    assert not (tmp_path / "ran").exists()
