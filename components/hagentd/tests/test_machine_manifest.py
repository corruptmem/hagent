"""TASK-297.1: the manifest of a machine image (design-machine section 3.5.1).

The manifest is untrusted. The tests prove the limits, the errors, the comparison
of the image with its release, and the choices that the machine gets.
"""

# ruff: noqa: F811 - the fixtures ``api`` and ``env``

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.agents import AgentDefinition
from hagent_app.machine import manifest
from hagent_app.machine.manifest import ManifestError, parse
from helpers.agents import definition
from helpers.wait import HANG_SECONDS, wait_until
from test_machine_harness import _get
from test_machine_images import _create, _nothing_made, _refused
from test_new_machine_agent import (
    Api,
    _machine_definition,
    api,  # noqa: F401
    env,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures("real_images")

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


# --------------------------------------------------------------- the choices


def _template(**changes: Any) -> Any:
    data = definition(kind="machine", machine={"template": changes})
    return AgentDefinition.from_json(json.dumps(data)).machine.template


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


@pytest.mark.parametrize(("key", "value"), BAD_VALUES)
def test_a_setting_refuses_another_value(key: str, value: Any) -> None:
    template = _template(settings={key: value, "SEARCH2": True})
    found = manifest.errors(parse(_bytes()), template)
    assert ["machine", "template", "settings", key] in [e["loc"] for e in found]
    assert manifest.accepted(parse(_bytes()), template) == ({}, {})


# ------------------------------------------------- the check of the image (AC 1)


async def _shown(api: Api) -> tuple[int, dict[str, Any]]:
    return await api.post("/api/machine/image/check", {"url": api.files.address})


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


# ------------------------------------------------------- the create (AC 2, AC 4)


def _file(api: Api, agent_id: str) -> Any:
    path = api.env.root / "run" / f"hagent-{agent_id}" / "template.json"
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


async def test_the_machine_gets_the_choices_and_each_later_change(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 2 and AC 3."""
    api.files.publish("v1.0.0", _bytes())
    agent_id = await _chosen(api)
    service = api.agents.service()
    agent = await service.get(agent_id)
    assert agent.definition.to_data()["machine"]["template"] == CHOICES
    path = api.env.root / "run" / f"hagent-{agent_id}" / "template.json"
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

    async def skip_background_change(*_: Any) -> None:
        pass

    monkeypatch.setattr(api.env.router, "_harness_changed", skip_background_change)
    # A save never waits for a lifecycle operation or publishes to the channel.
    async with api.env.machine._agent_lock(agent_id), asyncio.timeout(HANG_SECONDS):
        async with api.session.put(
            f"/api/agents/{agent_id}",
            json={"definition": data, "base_version": agent.version},
        ) as saved:
            assert saved.status == 200, await saved.text()
        assert _file(api, agent_id) == {"definition_version": 1, **CHOICES}

    async def incus_unavailable(_agent_id: str) -> None:
        msg = "Incus is unavailable"
        raise OSError(msg)

    machines = api.env.machine._machines()
    monkeypatch.setattr(machines, "check_own", incus_unavailable)
    inbox = api.env.machine.inbox
    assert inbox is not None
    await inbox.put(
        agent_id, "message", "operator", "Operator message", {"text": "Hello."}
    )
    status, received = await _get(
        Path(machines.paths(agent_id).channel_socket), "/inbox"
    )
    assert status == 200
    assert [item["kind"] for item in received["items"]] == ["message"]
    assert _file(api, agent_id) == {
        "definition_version": 2,
        "skills": {"systemd-services": False},
        "settings": {"STEPS": 5},
    }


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


# ------------------------------------------------------------------ the tar file


# ------------------------------------------------------------------ the database
