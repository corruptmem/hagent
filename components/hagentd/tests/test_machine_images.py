"""TASK-264.2: a machine agent starts from a published image that hagent
downloads, checks and imports (design-machine section 19).

A local server publishes the releases, and the machine is the fake Incus. The
fake checks the import as Incus 6.0.4 does. No test needs the network.
"""

# ruff: noqa: F811 - the fixtures ``api`` and ``env``

from __future__ import annotations

import asyncio
import io
import lzma
import sqlite3
import tarfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from hagent_app.backup import export
from hagent_app.harness.kinds import DEFAULT_IMAGE_URL
from hagent_app.machine.image_tar import RefusedError, inspect
from hagent_app.machine.images import WORK_DIR, Images, metadata_tar
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import machine_name
from hagent_app.settings.model import Actor
from hagent_app.settings.service import SettingsPersonOnlyError
from hagent_app.storage.migrate import default_source, migrate
from helpers.fake_incus import FakeIncus
from helpers.images import (
    TEST_IMAGE,
    Member,
    folder,
    image_file,
    member,
    pack,
    root_files,
    symlink,
)
from helpers.migrations import before
from helpers.wait import wait_until
from test_egress_refused_networks import PERSON, _settings
from test_machine_harness import _status

# ``api`` and ``env`` are fixtures.
from test_new_machine_agent import (
    Api,
    _machine_definition,
    api,  # noqa: F401
    env,  # noqa: F401
)

SETTING = "machine.default_image"
pytestmark = pytest.mark.usefixtures("real_images")


def _fake(api: Api) -> FakeIncus:
    assert api.env.fake is not None
    return api.env.fake


def _images(api: Api) -> Images:
    assert api.env.machine.images is not None
    return api.env.machine.images


def _work(api: Api) -> Path:
    return Path(api.env.ctx.config.data_dir) / WORK_DIR


async def _create(api: Api, name: str = "Planner", **body: Any) -> tuple[int, Any]:
    definition = {**_machine_definition(), "name": name}
    return await api.post("/api/machine/agents", {"definition": definition, **body})


async def _made(api: Api, name: str = "Planner", **body: Any) -> str:
    status, found = await _create(api, name, **body)
    assert status == 201, found
    agent_id = str(found["id"])
    await wait_until(lambda: _status(api.env, agent_id) == "Running")
    return agent_id


def _base(api: Api, agent_id: str) -> str:
    """The fingerprint of the image that the machine started from."""
    name = machine_name(api.env.machine._machines().config, agent_id)
    return str(_fake(api).instances[name]["config"]["volatile.base_image"])


async def _rows(api: Api, table: str) -> list[dict[str, Any]]:
    rows = await api.env.h.db.run(
        lambda c: c.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
    )
    return [dict(r) for r in rows]


async def _nothing_made(api: Api) -> None:
    """A create that failed leaves no agent, no image, no row and no file."""
    assert await api.env.h.agents.list_agents() == []
    assert _fake(api).instances == {}
    assert set(_fake(api).images) == {TEST_IMAGE}
    assert await _rows(api, "machine_images") == []
    assert await _rows(api, "machine_agent_images") == []
    assert list(_work(api).iterdir()) == []


# ------------------------------------------------------------- the setting


async def test_only_a_person_changes_the_default_image(tmp_path: Path) -> None:
    async with _settings(tmp_path) as settings:
        service, machine = settings.service(), settings.harness("machine")
        assert machine.default_image() == DEFAULT_IMAGE_URL
        other = "https://files.example.org/me/image.tar.xz"
        await service.update({SETTING: other}, PERSON)
        assert machine.default_image() == other
        # The image is code that runs as root in each new machine.
        with pytest.raises(SettingsPersonOnlyError, match=SETTING):
            await service.update({SETTING: DEFAULT_IMAGE_URL}, Actor("agent", "a" * 32))
        assert machine.default_image() == other
        await service.update({SETTING: None}, PERSON)
        assert machine.default_image() == DEFAULT_IMAGE_URL


# ------------------------------------------------- the page and the create


async def test_a_create_imports_the_image_and_starts_from_it(api: Api) -> None:
    """AC 1 and AC 3: the agent names the release and the hash. Incus gets the
    file as it is and the metadata of hagent."""
    sha256 = api.files.sha256("v1.0.0")
    image = {"url": api.files.address, "sha256": sha256}
    agent_id = await _made(api, image=image)

    fingerprint = _base(api, agent_id)
    found = _fake(api).images[fingerprint]
    assert found["parts"]["rootfs"] == api.files.releases["v1.0.0"]
    assert found["parts"]["metadata"] == metadata_tar(sha256)
    assert found["aliases"] == []
    create = next(
        b for m, p, b in _fake(api).requests if (m, p) == ("POST", "/1.0/instances")
    )
    assert create["source"] == {"type": "image", "fingerprint": fingerprint}
    status, shown = await api.get(f"/api/agents/{agent_id}/machine/image")
    assert status == 200
    created = shown["image"].pop("created_at")
    assert created
    assert shown["image"] == {
        "address": api.files.address,
        "url": api.files.pinned("v1.0.0"),
        "release": "v1.0.0",
        "sha256": sha256,
        "manifest": None,
        "manifest_sha256": None,
    }
    assert list(_work(api).iterdir()) == []


@pytest.mark.parametrize(
    "image",
    [
        "x",
        {"url": "https://x.example/a"},
        {"url": "https://x.example/a", "sha256": "short"},
        {"url": "https://x.example/a", "sha256": "0" * 64, "metadata": {}},
        {"url": 5, "sha256": "0" * 64},
    ],
)
async def test_a_bad_image_field_is_refused(api: Api, image: Any) -> None:
    status, body = await _create(api, image=image)
    assert (status, body["error"]["code"]) == (400, "invalid_body")
    await _nothing_made(api)


# ------------------------------------------------- the refusals (AC 2)


async def _refused(api: Api, code: str, status: int = 422) -> str:
    found, body = await _create(api)
    assert (found, body["error"]["code"]) == (status, code), body
    await _nothing_made(api)
    return str(body["error"]["message"])


async def test_a_wrong_hash_makes_no_agent(api: Api) -> None:
    api.files.hashes["v1.0.0"] = "0" * 64 + "  machine.tar.xz\n"
    assert api.files.sha256("v1.0.0") in await _refused(api, "hash_mismatch")


@pytest.mark.parametrize("chunked", [False, True])
async def test_a_file_that_is_too_large_makes_no_agent(
    api: Api,
    chunked: bool,
) -> None:
    """The limit holds with the size of the server and without it."""
    api.files.chunked = chunked
    size = len(api.files.releases["v1.0.0"])
    _images(api).fetcher = api.files.fetcher(max_bytes=size - 1)
    assert "larger than" in await _refused(api, "too_large")


async def test_a_redirect_away_from_https_is_refused(api: Api) -> None:
    api.files.asset = lambda _path: "ftp://files.example.org/x"
    await _refused(api, "invalid_url")


@pytest.mark.parametrize(
    ("version", "code"),
    [
        ("IMAGE_VERSION=11\n", "contract_mismatch"),
        ("IMAGE_VERSION=13\n", "contract_mismatch"),
        ("SOURCE=x\n", "image_refused"),
    ],
)
async def test_another_contract_makes_no_agent(
    api: Api,
    version: str,
    code: str,
) -> None:
    api.files.releases["v1.0.0"] = pack(root_files(version))
    await _refused(api, code)


# ------------------------------------------------------ the tar file


def _inspect(tmp_path: Path, data: bytes, **options: Any) -> dict[str, Any]:
    path = tmp_path / "x.tar.xz"
    path.write_bytes(data)
    return inspect(path, **options)


def _with(*more: Member) -> bytes:
    return pack([*root_files(), *more])


REFUSED: list[tuple[str, Iterable[Member], str]] = [
    ("absolute", [member("/etc/passwd", b"x")], "outside its root"),
    ("parent", [member("./usr/../../x", b"x")], "outside its root"),
    ("link up", [symlink("usr/x", "../../etc")], "leaves its root"),
    ("link up late", [symlink("usr/x", "a/../../../etc")], "leaves its root"),
    (
        "hard link up",
        [member("x", kind=tarfile.LNKTYPE, link="../etc/passwd")],
        "outside its root",
    ),
    (
        "hard link absolute",
        [member("x", kind=tarfile.LNKTYPE, link="/etc/passwd")],
        "outside its root",
    ),
    (
        "hard link to nothing",
        [member("x", kind=tarfile.LNKTYPE, link="etc/none")],
        "hard link to no file",
    ),
    (
        "through a link",
        [symlink("out", "/tmp"), member("out/x", b"x")],  # noqa: S108
        "writes through a link",
    ),
    (
        "through a later link",
        [member("out/x", b"x"), symlink("out", "/tmp")],  # noqa: S108
        "writes through a link",
    ),
    ("below a file", [member("f", b"x"), member("f/x", b"x")], "writes through"),
    ("twice", [member("etc/hagent-image", b"IMAGE_VERSION=12\n")], "two entries"),
    ("device", [member("etc/disk", kind=tarfile.BLKTYPE)], "type that is not"),
    ("pipe", [member("etc/pipe", kind=tarfile.FIFOTYPE)], "type that is not"),
    ("sparse", [member("etc/s", kind=tarfile.GNUTYPE_SPARSE)], "type that is not"),
    ("metadata", [member("metadata.yaml", b"{}")], "own Incus metadata"),
    ("templates", [folder("templates")], "own Incus metadata"),
    ("folder in use", [member("hagent/run/env", b"x")], "no empty folder"),
]


@pytest.mark.parametrize(
    ("more", "text"), [r[1:] for r in REFUSED], ids=[r[0] for r in REFUSED]
)
def test_a_bad_entry_is_refused(
    tmp_path: Path, more: Iterable[Member], text: str
) -> None:
    with pytest.raises(RefusedError, match=text):
        _inspect(tmp_path, _with(*more))


def _without(name: str) -> list[Member]:
    return [m for m in root_files() if m[0].name.rstrip("/") != name]


@pytest.mark.parametrize(
    ("members", "text"),
    [
        ([symlink(".", "/")], "root of the tar file is no folder"),
        (_without("./usr/sbin/init"), "no root file system"),
        (_without("./sbin"), "no root file system"),
        (
            [*_without("./usr/sbin/init"), member("./usr/sbin/init", b"", mode=0o755)],
            "no root file system",
        ),
        ([*_without("./sbin"), symlink("./sbin", "sbin")], "no root file system"),
        (_without("./hagent/ipc"), "no empty folder /hagent/ipc"),
        (
            [*_without("./hagent/run"), symlink("./hagent/run", "/etc")],
            "no empty folder /hagent/run",
        ),
        (_without("./etc/hagent-image"), "no IMAGE_VERSION"),
        (
            [*_without("./etc/hagent-image"), symlink("./etc/hagent-image", "x")],
            "no IMAGE_VERSION",
        ),
        (root_files("IMAGE_VERSION=12\nIMAGE_VERSION=11\n"), "no IMAGE_VERSION"),
        (root_files("IMAGE_VERSION=12\n" + "#" * 5000), "too large"),
    ],
)
def test_a_file_that_is_no_machine_image_is_refused(
    tmp_path: Path, members: list[Member], text: str
) -> None:
    with pytest.raises(RefusedError, match=text):
        _inspect(tmp_path, pack(members))


def _header(kind: bytes, size: int) -> bytes:
    info = tarfile.TarInfo("x")
    info.type, info.size = kind, size
    return info.tobuf(tarfile.GNU_FORMAT)


@pytest.mark.parametrize(
    ("data", "text"),
    [
        (b"", "ends too early"),
        (b"no xz file" * 10, "no valid xz file"),
        (image_file()[:-40], "ends too early"),
        (image_file() + b"x", "data after its end"),
        (image_file() + image_file(), "data after its end"),
        (lzma.compress(b"x" * 1024), "no valid tar file"),
        (lzma.compress(_header(tarfile.XHDTYPE, 1 << 30)), "header that is too large"),
        (
            lzma.compress(_header(tarfile.GNUTYPE_LONGNAME, 1 << 30)),
            "header that is too large",
        ),
        (
            lzma.compress(_header(tarfile.XHDTYPE, 5) + b"9 abc".ljust(512, b"\0")),
            "damaged extended header",
        ),
        (
            lzma.compress(
                _header(tarfile.XGLTYPE, 10) + b"10 path=x\n".ljust(512, b"\0")
            ),
            "global header",
        ),
        (
            lzma.compress(
                _header(tarfile.XHDTYPE, 24)
                + b"24 GNU.sparse.major=100\n".ljust(512, b"\0")
                + _header(tarfile.REGTYPE, 0)
            ),
            "sparse",
        ),
        (lzma.compress(bytes(1024) + b"x" * 512), "data after its end"),
    ],
)
def test_a_damaged_file_is_refused(tmp_path: Path, data: bytes, text: str) -> None:
    with pytest.raises(RefusedError, match=text):
        _inspect(tmp_path, data)


def test_a_file_that_unpacks_to_too_much_is_refused(tmp_path: Path) -> None:
    data = _with(member("zero", bytes(4_000_000)))
    assert len(data) < 10_000
    with pytest.raises(RefusedError, match="larger than 1000000 bytes"):
        _inspect(tmp_path, data, limit=1_000_000)


# ------------------------------------------------------ the metadata (AC 3)


def test_the_metadata_comes_only_from_hagent() -> None:
    sha256 = "ab" * 32
    data = metadata_tar(sha256)
    # The same file always gives the same image.
    assert data == metadata_tar(sha256)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        names = tar.getnames()
        text = tar.extractfile("metadata.yaml")
        assert text is not None
        found = yaml.safe_load(text)
    assert names == [
        "templates",
        "metadata.yaml",
        "templates/hostname.tpl",
        "templates/hosts.tpl",
    ]
    assert set(found["templates"]) == {"/etc/hostname", "/etc/hosts"}
    assert found["properties"]["hagent.image_sha256"] == sha256
    assert found["properties"]["hagent.image_version"] == "12"


# ------------------------------------------------------- the reuse (AC 4)


async def test_two_creates_at_the_same_time_download_once(api: Api) -> None:
    await asyncio.gather(_made(api, "One"), _made(api, "Two"))
    assert len(api.files.downloads) == 1
    assert len(await _rows(api, "machine_images")) == 1


async def _removed(api: Api, agent_id: str) -> None:
    """Wait until the app removed the machine and ended its own clean-up. A
    clean-up beside it does nothing."""
    await wait_until(lambda: _status(api.env, agent_id) is None)
    async with api.env.machine._agent_locks[agent_id]:
        pass


async def test_hagent_removes_only_its_unused_images(api: Api) -> None:
    """The clean-up keeps the image of each agent, the newest image, and each
    image that hagent did not import."""
    fake, machines = _fake(api), _images(api)
    old = await _made(api, "One")
    old_image = _base(api, old)
    api.files.releases["v1.0.1"] = image_file("new")
    api.files.latest = "v1.0.1"
    new_image = _base(api, await _made(api, "Two"))
    foreign = {**fake.images[old_image], "parts": {}}
    fake.images["a" * 64] = foreign
    await machines.clean_up()
    assert set(fake.images) == {TEST_IMAGE, "a" * 64, old_image, new_image}

    await api.agents.service().delete(old)
    await wait_until(lambda: old_image not in fake.images)
    assert set(fake.images) == {TEST_IMAGE, "a" * 64, new_image}
    # The newest image stays, also with no agent.
    for agent in await api.env.h.agents.list_agents():
        await api.agents.service().delete(agent.id)
    await wait_until(lambda: not fake.instances)
    await machines.clean_up()
    assert new_image in fake.images


async def test_an_image_in_use_by_another_machine_stays(api: Api) -> None:
    """A second install on the same Incus can use the same image. An alias
    shows that a person uses it."""
    fake, machines = _fake(api), _images(api)
    agent_id = await _made(api, "One")
    image = _base(api, agent_id)
    api.files.releases["v1.0.1"] = image_file("new")
    api.files.latest = "v1.0.1"
    await _made(api, "Two")
    fake.instances["other"] = {
        "config": {"volatile.base_image": image},
        "devices": {},
        "profiles": [],
        "status": "Stopped",
    }
    await api.agents.service().delete(agent_id)
    await _removed(api, agent_id)
    await machines.clean_up()
    assert image in fake.images
    del fake.instances["other"]
    fake.images[image]["aliases"] = [{"name": "mine"}]
    await machines.clean_up()
    assert image in fake.images
    fake.images[image]["aliases"] = []
    await machines.clean_up()
    assert image not in fake.images


async def test_the_client_refuses_the_delete_of_a_foreign_image(api: Api) -> None:
    incus = cast("IncusClient", api.env.machine._incus)
    assert await incus.delete_image(TEST_IMAGE) is False
    with pytest.raises(ValueError, match="fingerprint"):
        await incus.delete_image("f")
    assert TEST_IMAGE in _fake(api).images


# -------------------------------------------------- the start and the export


def test_the_export_leaves_out_the_downloads_and_old_deploy_keys(
    tmp_path: Path,
) -> None:
    for name in (WORK_DIR, "machine-templates", "machine-templates-git"):
        assert name in export.LEFT_OUT
    # A database from before TASK-264.2 can hold a deploy key.
    database = tmp_path / "copy.db"
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE app_settings (key TEXT, value TEXT)")
        conn.execute("CREATE TABLE machine_template_keys (agent_id TEXT, key TEXT)")
        conn.execute("INSERT INTO machine_template_keys VALUES ('a', 'not-a-key')")
    export._drop_keys(database)
    assert b"not-a-key" not in database.read_bytes()


# ------------------------------------------------------- the upgrade (AC 5)


NEW_TABLES = ("machine_images", "machine_agent_images")


def test_the_migration_keeps_the_agents_and_drops_the_templates(
    tmp_path: Path,
) -> None:
    """The schema of the production version, with an agent and a template."""
    conn = sqlite3.connect(tmp_path / "x.db", autocommit=True)
    conn.row_factory = sqlite3.Row
    source = tmp_path / "early"
    source.mkdir()
    for file in default_source().iterdir():
        if file.name.endswith(".sql") and file.name < "20261225212012":
            (source / file.name).write_text(file.read_text())
    migrate(conn, source)
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, '')",
        ("machine.default_template", '"https://x.example/a.git"'),
    )
    schema = {
        r["name"]: r["sql"]
        for r in conn.execute("SELECT name, sql FROM sqlite_master")
        if "machine_template" not in r["name"]
    }
    only = before(tmp_path / "only", 20261225212013)
    assert migrate(conn, only) == [20261225212012]
    after = {
        r["name"]: r["sql"] for r in conn.execute("SELECT name, sql FROM sqlite_master")
    }
    assert {k: v for k, v in after.items() if k in schema} == schema
    assert not any("machine_template" in name for name in after)
    assert set(NEW_TABLES) < set(after)
    assert conn.execute("SELECT count(*) FROM app_settings").fetchone()[0] == 0
