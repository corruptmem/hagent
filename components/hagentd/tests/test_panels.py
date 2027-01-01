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
SEND = {"key": "same", "data_revision": 1, "revision": 1, "action": ACTION}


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


def test_controls_have_fixed_meanings_and_context_paths_exist() -> None:
    raw = deepcopy(FORM)
    root, _, picker, _, button, label = raw["a2ui"]["createSurface"]["components"]
    for field, key in ((picker["options"][0], "label"), (label, "text")):
        original = field[key]
        field[key] = {"@path": "/title"}
        with pytest.raises(panels.PanelError):
            panels.snapshot(raw)
        field[key] = original
    root["children"].append("route")
    with pytest.raises(panels.PanelError, match="once"):
        panels.snapshot(raw)
    root["children"].pop()
    button["@checks"] = []
    with pytest.raises(panels.PanelError, match="@checks"):
        panels.snapshot(raw)
    del button["@checks"]
    context = button["action"]["event"]["context"]
    stored = panels.snapshot(raw)
    for case in CASES["badContext"]:
        context["note"] = case["value"]
        with pytest.raises(panels.PanelError, match=case["reason"]):
            panels.snapshot(raw)
        with pytest.raises(panels.PanelError, match=case["reason"]):
            panels.edit(
                {**stored, **raw},
                "PATCH",
                {"revision": 1, "dataModel": {"title": "Walk now"}},
            )
    context["note"] = {"@path": "/absent"}
    with pytest.raises(panels.PanelError, match="missing context path"):
        panels.snapshot(raw)
    context["note"] = [21.0]
    panel = panels.snapshot(raw)
    action: panels.Object = {
        **ACTION,
        "context": {"route": ["lake"], "minutes": 30, "note": [21]},
    }
    panels.action_for(panel, action, 1)
    action["context"]["note"] = [True]
    with pytest.raises(panels.PanelError, match="changed action"):
        panels.action_for(panel, action, 1)


async def test_actions_check_the_stored_controls_and_retry_once(env: Env) -> None:
    agent = await env.machine_agent()
    post = await env.post(
        agent.id,
        {"text": "Pick a walk", "title": "Walk", "notify": "normal", "panel": FORM},
    )
    assert env.notifier.notices[0].title == "Pick a walk"
    ident = post["id"]
    url = f"/api/agents/{agent.id}/machine/messages/{ident}/panel-action"
    status, _ = await env.call(
        agent.id,
        "PATCH",
        f"/messages/{ident}/panel",
        {"revision": 1, "dataModel": {"title": "New heading"}},
    )
    assert status == 200
    async with _ui(env.ctx.config, env.ctx, _chat_routes(env)) as ui:
        for context in (
            {"route": ["other"], "minutes": 30},
            {"route": [], "minutes": 35},
        ):
            bad = {**SEND, "action": {**ACTION, "context": context}}
            assert (await ui.send(BOB, "POST", url, bad))[0] == 400
        receipt = await ui.ok(BOB, "POST", url, SEND)
        assert receipt == await ui.ok(BOB, "POST", url, SEND)
        changed = {**ACTION, "context": {"route": ["park"], "minutes": 20}}
        assert (await ui.send(BOB, "POST", url, {**SEND, "action": changed}))[0] == 409
        assert (await ui.send(BOB, "POST", url, {**SEND, "key": "new"}))[0] == 409
    _, found = await env.call(agent.id, "GET", f"/messages/{ident}")
    assert found["panel"]["submission"] == {
        "user_id": "bob",
        "user_name": "Bob",
        "values": {"route": ["lake"], "time": 30},
    }
    _, listing = await env.call(agent.id, "GET", "/messages")
    assert "panel" not in listing["messages"][0]
    (item,) = await env.read(agent.id, inbox="walks")
    assert item["id"] == receipt["item_id"] and item["kind"] == "panel_action"
    assert item["data"] == {
        "user_id": "bob",
        "user_name": "Bob",
        "message_id": ident,
        "revision": 1,
        "data_revision": 1,
        "current_data_revision": 2,
        "unchecked_fields": [],
        "action": ACTION,
        "context_untrusted": True,
    }


async def test_panel_scope_and_revisions(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(panels.LIMITS, "edits_per_minute", 3)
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
    assert (await env.call(agent.id, "PUT", path, replacement))[0] == 429


async def test_panel_receipts_share_an_agent_limit_until_post_deletion(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(panels.LIMITS, "receipts_per_agent", 1)

    async def panel(agent: str) -> str:
        post = await env.post(agent, {"text": "Walk", "panel": FORM})
        return f"/api/agents/{agent}/machine/messages/{post['id']}/panel-action"

    agent, other = await env.machine_agent(), await env.machine_agent()
    first, second = await panel(agent.id), await panel(agent.id)
    assert (await env.api.post(first, json=SEND)).status == 202
    assert (await env.api.post(second, json=SEND)).status == 429
    assert (await env.api.post(first, json=SEND)).status == 202
    assert (await env.api.post(await panel(other.id), json=SEND)).status == 202
    await env.db(
        "DELETE FROM code_chat_posts WHERE id IN"
        " (SELECT post FROM panel_actions WHERE agent_id=?)",
        agent.id,
    )
    assert (await env.api.post(second, json=SEND)).status == 202
