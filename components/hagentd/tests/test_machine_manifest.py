"""TASK-297.1: the manifest of a machine image (design-machine section 3.5.1).

The manifest is untrusted. The tests prove the limits, the errors, the comparison
of the image with its release, and the choices that the machine gets.
"""

# ruff: noqa: F811 - the fixtures ``api`` and ``env``

from __future__ import annotations

import json
import tarfile
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.agents import AgentDefinition
from hagent_app.machine import images, manifest
from hagent_app.machine.image_tar import MAX_MANIFEST_BYTES, RefusedError, inspect
from hagent_app.machine.images import ImageError
from hagent_app.machine.manifest import ManifestError, parse
from hagent_app.storage import connect, migrate
from helpers.agents import definition, old_agent
from helpers.images import folder, image_file, member, pack, root_files, symlink
from helpers.migrations import before
from helpers.wait import wait_until
from pydantic import ValidationError
from test_machine_images import _create, _made, _nothing_made, _refused, _rows
from test_new_machine_agent import (
    Api,
    _machine_definition,
    api,  # noqa: F401
    env,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures("real_images")

VERSION = 20261231032051
REVERT = (
    Path(__file__).resolve().parents[1]
    / f"src/hagent_app/storage/revert/{VERSION}_image_manifests.sql"
)
HISTORY = {
    "key": "AGENTD_HISTORY_TOKENS",
    "type": "choice",
    "label": "Length of the history",
    "help": "How much of the chat the model reads.",
    "default": "60000",
    "choices": [
        {"value": "20000", "label": "Short", "hint": "Costs less"},
        {"value": "60000", "label": "Normal", "hint": ""},
    ],
}
SETTINGS: list[dict[str, Any]] = [
    HISTORY,
    {"key": "SEARCH", "type": "toggle", "label": "Search", "default": True},
    {"key": "TONE", "type": "text", "label": "Tone", "default": "calm"},
    {
        "key": "STEPS",
        "type": "number",
        "label": "Steps",
        "default": 20,
        "min": 1,
        "max": 100,
    },
    {"key": "SMALL_MODEL", "type": "model", "label": "Small model", "default": None},
    {"key": "EFFORT", "type": "effort", "label": "Effort", "default": "low"},
    {
        "key": "TOKENS",
        "type": "number",
        "label": "Tokens",
        "default": 4096,
        "integer": True,
    },
    {
        "key": "PREFIX",
        "type": "choice",
        "label": "Prefix",
        "default": "a",
        "choices": [
            {"value": "a", "label": "Letter"},
            {"value": "", "label": "No prefix"},
        ],
    },
]
SKILLS = [
    {
        "name": "systemd-services",
        "title": "Services",
        "description": "Runs a program as a service.",
        "default": True,
    },
    {"name": "charts", "title": "Charts", "description": "Draws.", "default": False},
]
GOOD: dict[str, Any] = {
    "manifest": 1,
    "name": "Default agent",
    "description": "An agent for the home.",
    "skills": SKILLS,
    "settings": SETTINGS,
}
CHOICES = {
    "skills": {"charts": True},
    "settings": {"AGENTD_HISTORY_TOKENS": "20000", "SEARCH": False},
}


def _bytes(**changes: Any) -> bytes:
    return json.dumps({**GOOD, **changes}).encode()


def _setting(**changes: Any) -> bytes:
    """A manifest with one setting."""
    base = {"key": "A", "type": "text", "label": "A"}
    return _bytes(settings=[{**base, **changes}])


def _skill(**changes: Any) -> bytes:
    return _bytes(skills=[{**SKILLS[0], **changes}])


# --------------------------------------------------------------- the file (AC 5)


def test_a_good_manifest_keeps_its_fields_and_drops_unknown_ones() -> None:
    found = parse(_bytes(later={"x": 1}, skills=[{**SKILLS[0], "later": 2}])).to_data()
    assert found["name"] == "Default agent"
    assert found["skills"] == [SKILLS[0]]
    assert "later" not in found
    assert [s["key"] for s in found["settings"]] == [s["key"] for s in SETTINGS]
    assert found["settings"][0] == HISTORY
    assert found["settings"][4]["default"] is None


def test_a_manifest_needs_no_skills_and_no_settings() -> None:
    found = parse(b'{"manifest": 1, "name": "Small"}')
    assert (found.skills, found.settings) == ((), ())


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"", "JSON"),
        (b"<html>", "JSON"),
        (b"[]", "object"),
        (b"\xff\xfe", "JSON"),
        (b"[" * 60_000, "JSON"),
        (b"{}", "version 1"),
        (_bytes(manifest=2), "version 1"),
        (_bytes(manifest=True), "version 1"),
        (_bytes(name=" "), "name: .*blank"),
        (_bytes(name="x" * 101), "name: .*100"),
        (_bytes(description="x" * 1025), "description: .*1024"),
        (_bytes(skills=[{**SKILLS[0], "name": f"s-{n}"} for n in range(51)]), "50"),
        (_bytes(settings=[{**HISTORY, "key": f"S{n}"} for n in range(51)]), "50"),
        (_bytes(skills=[SKILLS[0], SKILLS[0]]), "two skills"),
        (_bytes(settings=[HISTORY, HISTORY]), "two settings"),
        (_skill(name="../../etc"), "skills.0.name"),
        (_skill(name="__proto__"), "skills.0.name"),
        (_skill(default="yes"), "skills.0.default"),
        (_skill(title="x" * 101), "skills.0.title: .*100"),
        (_setting(type="html"), "settings.0: .*'html'"),
        (_setting(key="A B"), "settings.0.text.key"),
        (_setting(key="__proto__"), "settings.0.text.key"),
        (_setting(default=5), "settings.0.text.default"),
        (_setting(type="toggle"), "default: .*required"),
        (_setting(type="choice", default="a", choices=[]), "choices"),
        (_setting(type="choice", default="a"), "choices: .*required"),
        (
            _setting(
                type="choice", default="z", choices=[{"value": "a", "label": "A"}]
            ),
            "none of the choices",
        ),
        (
            _setting(
                type="choice", default="a", choices=[{"value": "a", "label": "A"}] * 2
            ),
            "same value",
        ),
        (
            _setting(
                type="choice",
                default="0",
                choices=[{"value": str(n), "label": "A"} for n in range(51)],
            ),
            "50",
        ),
        (_setting(type="number", min=5, max=1), "min is more than max"),
        (_setting(type="number", default=0, min=1), "at least 1"),
        (_setting(type="number", default=1e300), "default"),
        (_setting(type="number", default=1.5, integer=True), "whole number"),
        (_setting(type="number", integer="yes"), "integer"),
        (b'{"manifest": 1, "name": "a", "description": NaN}', "description|JSON"),
        (_setting(type="model", default="any"), "default"),
        (_setting(type="effort", default="huge"), "default"),
    ],
)
def test_a_bad_manifest_has_a_clear_error(data: bytes, reason: str) -> None:
    with pytest.raises(ManifestError, match=reason) as found:
        parse(data)
    assert len(str(found.value)) < 1000


@pytest.mark.parametrize(
    "text", ["two\nlines", "nul\0", "\u202eturned", "tag\U000e0041", "a\u2028b"]
)
def test_a_label_is_one_line_of_plain_text(text: str) -> None:
    for data in (
        _bytes(name=text),
        _bytes(description=text),
        _skill(title=text),
        _skill(description=text),
        _setting(label=text),
        _setting(help=text),
    ):
        with pytest.raises(ManifestError, match="one line"):
            parse(data)


def test_html_in_a_label_stays_text() -> None:
    text = "<b onclick=x>**Bold**</b>"
    assert parse(_bytes(name=text)).name == text


def test_a_manifest_has_a_size_limit() -> None:
    assert manifest.MAX_BYTES == MAX_MANIFEST_BYTES
    parse(_bytes(pad="x" * 50_000))
    with pytest.raises(ManifestError, match="larger than 65536 bytes"):
        parse(_bytes(pad="x" * 65_536))


# --------------------------------------------------------------- the choices


def _template(**changes: Any) -> Any:
    data = definition(kind="machine", machine={"template": changes})
    return AgentDefinition.from_json(json.dumps(data)).machine.template


GOOD_VALUES = [
    ("AGENTD_HISTORY_TOKENS", "20000"),
    ("SEARCH", False),
    ("TONE", ""),
    ("TONE", None),
    ("STEPS", 100),
    ("STEPS", 1.5),
    ("TOKENS", 1200),
    ("TOKENS", 1200.0),
    ("TOKENS", None),
    ("PREFIX", ""),
    ("SMALL_MODEL", "openai/gpt-5.2"),
    ("SMALL_MODEL", None),
    ("EFFORT", "high"),
]
BAD_VALUES = [
    ("AGENTD_HISTORY_TOKENS", "5"),
    ("AGENTD_HISTORY_TOKENS", 20000),
    ("AGENTD_HISTORY_TOKENS", None),
    ("SEARCH", "true"),
    ("SEARCH", None),
    ("TONE", 5),
    ("TONE", "a\nb"),
    ("STEPS", 0),
    ("STEPS", 101),
    ("STEPS", True),
    ("STEPS", "20"),
    ("TOKENS", 1200.5),
    ("PREFIX", None),
    ("SMALL_MODEL", "gpt"),
    ("SMALL_MODEL", "openai/*"),
    ("EFFORT", "huge"),
    ("NOT_THERE", True),
]


@pytest.mark.parametrize(("key", "value"), GOOD_VALUES)
def test_a_setting_takes_a_value_of_its_type(key: str, value: Any) -> None:
    template = _template(settings={key: value})
    assert manifest.errors(parse(_bytes()), template) == []
    assert manifest.accepted(parse(_bytes()), template) == ({}, {key: value})


@pytest.mark.parametrize(("key", "value"), BAD_VALUES)
def test_a_setting_refuses_another_value(key: str, value: Any) -> None:
    template = _template(settings={key: value, "SEARCH2": True})
    found = manifest.errors(parse(_bytes()), template)
    assert ["machine", "template", "settings", key] in [e["loc"] for e in found]
    assert manifest.accepted(parse(_bytes()), template) == ({}, {})


def test_an_image_with_no_manifest_takes_no_choice() -> None:
    template = _template(**CHOICES)
    assert len(manifest.errors(None, template)) == 3
    assert manifest.accepted(None, template) == ({}, {})
    assert manifest.errors(None, _template()) == []


@pytest.mark.parametrize(
    "template",
    [
        {"skills": {"Bad Name": True}},
        {"skills": {"charts": "on"}},
        {"skills": {f"s-{n}": True for n in range(51)}},
        {"settings": {"a b": 1}},
        {"settings": {"A": [1]}},
        {"settings": {"A": {"b": 1}}},
        {"settings": {"A": "x" * 1001}},
        {"settings": {"A": 1e16}},
        {"settings": {f"A{n}": 1 for n in range(51)}},
        {"other": {}},
    ],
)
def test_the_definition_has_its_own_limits(template: Any) -> None:
    with pytest.raises(ValidationError):
        _template(**template)


def test_a_definition_with_no_choice_has_no_new_key() -> None:
    data = definition(kind="machine", machine={"template": {}})
    found = AgentDefinition.from_json(json.dumps(data))
    assert "template" not in found.to_data()["machine"]
    chosen = definition(kind="machine", machine={"template": CHOICES})
    found = AgentDefinition.from_json(json.dumps(chosen))
    assert found.to_data()["machine"]["template"] == CHOICES
    assert AgentDefinition.from_json(found.to_json()) == found


# ------------------------------------------------- the check of the image (AC 1)


async def _shown(api: Api) -> tuple[int, dict[str, Any]]:
    return await api.post("/api/machine/image/check", {"url": api.files.address})


async def test_the_check_gives_the_manifest_with_no_download(api: Api) -> None:
    api.files.publish("v1.0.0", _bytes())
    status, found = await _shown(api)
    assert status == 200, found
    assert found["manifest"] == parse(_bytes()).to_data()
    assert found["manifest_sha256"] == images.manifest_hash(_bytes())
    assert api.files.downloads == []


@pytest.mark.parametrize("missing", [403, 404, 410])
async def test_the_check_says_that_a_release_has_none(api: Api, missing: int) -> None:
    api.files.manifest_status = missing
    status, found = await _shown(api)
    assert (status, found["manifest"], found["manifest_sha256"]) == (200, None, None)
    await _made(api)


async def test_a_server_fault_does_not_hide_a_manifest(api: Api) -> None:
    api.files.manifest_status = 500
    status, found = await _shown(api)
    assert (status, found["error"]["code"]) == (502, "fetch_failed")
    assert "manifest" in found["error"]["message"]


@pytest.mark.parametrize(
    ("data", "code", "text"),
    [
        (_bytes(manifest=2), "manifest_invalid", "This image cannot be used: "),
        (_setting(type="html"), "manifest_invalid", "The cause: settings.0"),
        (b"x" * 70_000, "too_large", "the manifest of the image"),
    ],
)
async def test_a_bad_manifest_stops_the_check_and_the_create(
    api: Api, data: bytes, code: str, text: str
) -> None:
    api.files.manifests["v1.0.0"] = data
    status, found = await _shown(api)
    assert (status, found["error"]["code"]) == (422, code)
    assert text in found["error"]["message"]
    await _refused(api, code)
    assert api.files.downloads == []


async def test_the_manifest_follows_the_network_rules_of_the_hash(api: Api) -> None:
    """The fetcher of the tests takes ``http`` only. The manifest then goes away to
    another scheme."""
    plain = api.files.asset
    assert plain is None
    api.files.asset = lambda path: (
        "ftp://files.example.org/x" if path.endswith(".manifest.json") else path
    )
    status, found = await _shown(api)
    assert (status, found["error"]["code"]) == (422, "invalid_url")


# ------------------------------------------------------- the create (AC 2, AC 4)


def _file(api: Api, agent_id: str) -> Any:
    path = api.env.root / "meta" / f"hagent-{agent_id}" / "template.json"
    return json.loads(path.read_text())


async def _chosen(api: Api, name: str = "Planner") -> str:
    machine = {"template": CHOICES}
    data = _machine_definition(machine=machine)
    _, shown = await _shown(api)
    image = {k: shown[k] for k in ("sha256", "manifest_sha256")}
    body = {"definition": {**data, "name": name}}
    status, found = await api.post(
        "/api/machine/agents",
        {**body, "image": {**image, "url": shown["address"]}},
    )
    assert status == 201, found
    return str(found["id"])


async def test_the_machine_gets_the_choices_and_each_later_change(api: Api) -> None:
    """AC 2 and AC 3."""
    api.files.publish("v1.0.0", _bytes())
    agent_id = await _chosen(api)
    service = api.agents.service()
    agent = await service.get(agent_id)
    assert agent.definition.to_data()["machine"]["template"] == CHOICES
    path = api.env.root / "meta" / f"hagent-{agent_id}" / "template.json"
    await wait_until(path.exists)
    assert _file(api, agent_id) == {"definition_version": 1, **CHOICES}

    status, shown = await api.get(f"/api/agents/{agent_id}/machine/image")
    assert status == 200
    assert shown["image"]["manifest"] == parse(_bytes()).to_data()

    # A later save. A choice that the image does not take never reaches the machine.
    data = agent.definition.to_data()
    data["machine"]["template"] = {
        "skills": {"systemd-services": False, "unknown": True},
        "settings": {"STEPS": 5, "EFFORT": "huge"},
    }
    await service.update(agent_id, AgentDefinition.from_json(json.dumps(data)))
    await wait_until(lambda: _file(api, agent_id)["definition_version"] == 2)
    assert _file(api, agent_id) == {
        "definition_version": 2,
        "skills": {"systemd-services": False},
        "settings": {"STEPS": 5},
    }


async def test_a_copy_and_a_restart_keep_the_manifest(api: Api) -> None:
    api.files.publish("v1.0.0", _bytes())
    agent_id = await _chosen(api)
    routes = api.env.machine.new_agent_api(cast("Any", api.agents))
    copy = await routes.copy(agent_id, "Copy", person=None)
    assert copy.definition.to_data()["machine"]["template"] == CHOICES
    path = api.env.root / "meta" / f"hagent-{copy.id}" / "template.json"
    await wait_until(path.exists)
    assert _file(api, copy.id) == {"definition_version": 1, **CHOICES}
    # The next start of the app reads the manifests from the database.
    store = api.env.machine.images
    assert store is not None
    store._manifests.clear()
    await store.load()
    for one in (agent_id, copy.id):
        assert store.manifest_of(one) == parse(_bytes())
    store.forget(copy.id)
    assert store.manifest_of(copy.id) is None


async def test_the_create_refuses_a_choice_that_the_image_does_not_have(
    api: Api,
) -> None:
    """The error names the field. It costs no download."""
    api.files.publish("v1.0.0", _bytes())
    bad = {"skills": {"nothing": True}, "settings": {"STEPS": 500}}
    data = _machine_definition(machine={"template": bad})
    status, body = await api.post("/api/machine/agents", {"definition": data})
    assert (status, body["error"]["code"]) == (422, "definition_invalid")
    assert [e["loc"] for e in body["error"]["details"]] == [
        ["machine", "template", "skills", "nothing"],
        ["machine", "template", "settings", "STEPS"],
    ]
    assert api.files.downloads == []
    await _nothing_made(api)
    # The create of ``POST /api/agents`` has the same check.
    routes = api.env.machine.new_agent_api(cast("Any", api.agents))
    with pytest.raises(Exception, match="not valid"):
        await routes.create(AgentDefinition.from_json(json.dumps(data)), person=None)


@pytest.mark.parametrize(
    ("inside", "shown", "reason"),
    [
        (_bytes(name="Other"), _bytes(), "not the one that its release shows"),
        (_bytes() + b"\n", _bytes(), "not the one that its release shows"),
        (None, _bytes(), "the image has none"),
        (_bytes(), None, "its release does not show it"),
    ],
)
async def test_another_manifest_in_the_image_makes_no_agent(
    api: Api, inside: bytes | None, shown: bytes | None, reason: str
) -> None:
    """AC 4: the bytes are compared."""
    api.files.releases["v1.0.0"] = image_file(manifest=inside)
    if shown is not None:
        api.files.manifests["v1.0.0"] = shown
    assert reason in await _refused(api, "manifest_mismatch")
    assert len(api.files.downloads) == 1


async def test_an_empty_manifest_is_not_a_missing_one(api: Api) -> None:
    """The file is in the image, and the release shows none. ``image_file`` leaves out
    a manifest of ``None`` only."""
    api.files.releases["v1.0.0"] = image_file(manifest=b"")
    message = await _refused(api, "image_refused")
    assert "hagent-manifest.json is empty" in message
    assert len(api.files.downloads) == 1


async def test_an_imported_image_is_compared_again(api: Api) -> None:
    """The second create needs no download. The release then shows another manifest
    for the same image."""
    api.files.publish("v1.0.0", _bytes())
    await _made(api, "One")
    api.files.manifests["v1.0.0"] = _bytes(name="Other")
    status, body = await _create(api, "Two")
    assert (status, body["error"]["code"]) == (422, "manifest_mismatch")
    del api.files.manifests["v1.0.0"]
    status, body = await _create(api, "Two")
    assert (status, body["error"]["code"]) == (422, "manifest_mismatch")
    assert len(api.files.downloads) == 1


async def test_a_new_manifest_after_the_check_makes_no_agent(api: Api) -> None:
    api.files.publish("v1.0.0", _bytes())
    _, shown = await _shown(api)
    api.files.manifests["v1.0.0"] = _bytes(name="Other")
    for one in (shown["manifest_sha256"], None):
        image = {"url": shown["address"], "sha256": shown["sha256"]}
        status, body = await _create(api, image={**image, "manifest_sha256": one})
        assert (status, body["error"]["code"]) == (409, "image_changed")
    status, body = await _create(api, image={**image, "manifest_sha256": "x"})
    assert (status, body["error"]["code"]) == (400, "invalid_body")
    assert api.files.downloads == []
    await _nothing_made(api)


async def test_a_client_that_names_no_manifest_can_still_create(api: Api) -> None:
    api.files.publish("v1.0.0", _bytes())
    image = {"url": api.files.address, "sha256": api.files.sha256("v1.0.0")}
    await _made(api, image=image)


async def test_an_image_of_an_older_hagent_is_read_again(api: Api) -> None:
    """An older app imported the image and did not look for a manifest. Incus keeps
    the image, and the app reads the file once more."""
    api.files.publish("v1.0.0", _bytes())
    old = await _made(api, "One")
    await api.env.h.db.run(
        lambda c: c.executescript(
            "UPDATE machine_images SET manifest = NULL;"
            "UPDATE machine_agent_images SET manifest = NULL;"
        )
    )
    store = api.env.machine.images
    assert store is not None
    await store.load()
    assert store.manifest_of(old) is None
    assert (await _shown(api))[1]["imported"] is False
    new = await _made(api, "Two")
    assert len(api.files.downloads) == 2
    assert store.manifest_of(new) == parse(_bytes())
    assert len(await _rows(api, "machine_images")) == 1
    assert (await _shown(api))[1]["imported"] is True
    # The record of the old agent stays with no manifest. Its copy gets one.
    routes = api.env.machine.new_agent_api(cast("Any", api.agents))
    copy = await routes.copy(old, "Three", person=None)
    assert store.manifest_of(copy.id) == parse(_bytes())


async def test_an_old_image_with_no_manifest_needs_no_new_download(api: Api) -> None:
    await _made(api, "One")
    await api.env.h.db.run(
        lambda c: c.execute("UPDATE machine_images SET manifest = NULL")
    )
    assert (await _shown(api))[1]["imported"] is True
    await _made(api, "Two")
    assert len(api.files.downloads) == 1


def test_a_bad_stored_manifest_counts_as_none() -> None:
    """The image of a copy can have a manifest that nobody checked."""
    assert images.known(b"{") is None
    assert images.known(b"") is None
    with pytest.raises(ImageError):
        images._same_manifest(b"{", images.Source("a", "a", None, "0" * 64))


# ------------------------------------------------------------------ the tar file


def _inspected(tmp_path: Path, *more: Any) -> dict[str, Any]:
    path = tmp_path / "x.tar.xz"
    path.write_bytes(pack([*root_files(), *more]))
    return inspect(path)


PLACE = "etc/hagent-manifest.json"


@pytest.mark.parametrize(
    ("more", "reason"),
    [
        ([symlink(PLACE, "/srv/other.json")], "no regular file"),
        ([folder(PLACE)], "no regular file"),
        ([member("a", b"{}"), member(PLACE, kind=tarfile.LNKTYPE, link="a")], "regula"),
        ([member(PLACE, b"x" * (MAX_MANIFEST_BYTES + 1))], "too large"),
        ([member(PLACE, b"")], "is empty"),
    ],
)
def test_the_manifest_in_the_image_is_a_small_file(
    tmp_path: Path, more: Any, reason: str
) -> None:
    with pytest.raises(RefusedError, match=reason):
        _inspected(tmp_path, *more)


def test_the_check_of_the_tar_file_gives_the_bytes(tmp_path: Path) -> None:
    assert _inspected(tmp_path)["manifest"] is None
    assert _inspected(tmp_path, member(PLACE, b"\xff{"))["manifest"] == "/3s="


# ------------------------------------------------------------------ the database


def test_the_older_release_can_read_each_agent_after_the_revert(tmp_path: Path) -> None:
    def schema() -> set[tuple[str, str]]:
        rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE sql NOT NULL")
        return {(str(r[0]), str(r[1])) for r in rows}

    def stored(agent_id: str) -> Any:
        row = conn.execute(
            "SELECT definition FROM agent_versions WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        return json.loads(row["definition"])

    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, VERSION))
    old = schema()
    only = before(tmp_path / "only", VERSION + 1)
    assert migrate(conn, only) == [VERSION]
    plain = old_agent(conn, definition(name="Plain")).id
    chosen = old_agent(conn, definition(name="B", machine__template=CHOICES)).id
    # An old version that nothing can read. The schema permits it.
    broken = old_agent(conn, definition(name="Broken")).id
    conn.execute(
        "UPDATE agent_versions SET definition = 'broken' WHERE agent_id = ?", (broken,)
    )
    conn.commit()
    wanted = stored(plain)
    conn.executescript(REVERT.read_text())
    assert stored(plain) == wanted
    assert "template" not in stored(chosen)["machine"]
    [kept] = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ?", (broken,)
    ).fetchone()
    assert kept == "broken"
    assert schema() == old
    assert migrate(conn, only) == [VERSION]
    conn.close()
