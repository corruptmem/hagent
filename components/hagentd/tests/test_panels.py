"""One set of example panels for the channel and browser."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
from hagent_app.machine import panels
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - fixture
from test_message_people import BOB
from test_people import _chat_routes, _ui

CASES = json.loads(
    (Path(__file__).parents[2] / "web/src/test/fixtures/panels.json").read_text()
)
FORM = {"format": 1, "a2ui": CASES["form"], "inbox": "walks"}
ACTION = {
    "sourceComponentId": "send",
    "surfaceId": "plan",
    "name": "choose",
    "context": {"route": ["lake"], "minutes": 30},
}
SEND = {"key": "same", "revision": 1, "action": ACTION}


def test_panel_limits_count_the_expansion() -> None:
    msg = deepcopy(CASES["list"])
    raw = {"format": 1, "a2ui": msg}
    surface = msg["createSurface"]
    root, line = surface["components"]
    panels.snapshot(raw)
    for bad in CASES["badPaths"]:
        root["children"]["path"] = bad
        with pytest.raises(panels.PanelError, match="path"):
            panels.snapshot(raw)
    root["children"]["path"] = "/items"
    for bad in CASES["badCalls"]:
        line["text"]["@call"] = bad
        with pytest.raises(panels.PanelError, match="function"):
            panels.snapshot(raw)
    line["text"]["@call"] = "formatString"
    surface["dataModel"]["items"] = [{"label": "x" * 200}] * 100
    with pytest.raises(panels.PanelError, match="total_text"):
        panels.snapshot(raw)
    with pytest.raises(panels.PanelError, match="bytes"):
        panels.snapshot(
            {
                **raw,
                "a2ui": {**msg, "createSurface": {"dataModel": {"x": "熱" * 45000}}},
            }
        )


async def test_actions_check_the_stored_controls_and_retry_once(env: Env) -> None:
    agent = await env.machine_agent()
    post = await env.post(
        agent.id,
        {"text": "Pick a walk", "title": "Walk", "notify": "normal", "panel": FORM},
    )
    assert env.notifier.notices[0].title == "Pick a walk"
    ident = post["id"]
    url = f"/api/agents/{agent.id}/machine/messages/{ident}/panel-action"
    async with _ui(env.ctx.config, env.ctx, _chat_routes(env)) as ui:
        for context in (
            {"route": ["other"], "minutes": 30},
            {"route": [], "minutes": 35},
        ):
            bad = {**SEND, "action": {**ACTION, "context": context}}
            assert (await ui.send(BOB, "POST", url, bad))[0] == 400
        receipt = await ui.ok(BOB, "POST", url, SEND)
        assert receipt == await ui.ok(BOB, "POST", url, SEND)
        assert (await ui.send(BOB, "POST", url, {**SEND, "key": "new"}))[0] == 409
    (item,) = await env.read(agent.id, inbox="walks")
    assert item["id"] == receipt["item_id"] and item["kind"] == "panel_action"
    assert item["data"] == {
        "user_id": "bob",
        "user_name": "Bob",
        "message_id": ident,
        "revision": 1,
        "data_revision": 1,
        "action": ACTION,
        "context_untrusted": True,
    }


async def test_panel_scope_and_revisions(env: Env) -> None:
    agent, other = await env.machine_agent(), await env.machine_agent()
    ident = (await env.post(agent.id, {"text": "Walk", "panel": FORM}))["id"]
    path = f"/messages/{ident}/panel"
    url = f"/api/agents/{agent.id}/machine/messages/{ident}/panel-action"
    assert (
        await env.api.post(url.replace(agent.id, other.id), json=SEND)
    ).status == 404
    assert (await env.call(other.id, "DELETE", path + "?revision=1"))[0] == 404
    replacement = {"revision": 1, "text": "Again", "panel": {**FORM, "mode": "repeat"}}
    assert (await env.call(agent.id, "PUT", path, replacement))[0] == 200
    assert (await env.api.post(url, json=SEND)).status == 409
    status, post = await env.call(
        agent.id, "PATCH", path, {"revision": 2, "dataModel": {"title": "Walk now"}}
    )
    assert status == 200 and post["panel"]["data_revision"] == 2
    for key in ("a", "b"):
        assert (
            await env.api.post(url, json={**SEND, "key": key, "revision": 2})
        ).status == 202
    assert (await env.call(agent.id, "DELETE", path + "?revision=2"))[0] == 200
    assert (await env.api.post(url, json={**SEND, "revision": 2})).status == 409
    assert len(await env.read(agent.id, inbox="walks")) == 2
