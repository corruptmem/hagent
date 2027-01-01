"""One set of example panels for the channel and browser."""

from __future__ import annotations

import asyncio
import json
import time
from copy import deepcopy
from datetime import datetime
from pathlib import Path

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.machine import ha_api, panel_values, panels
from hagent_app.tools.audit import AuditLog
from helpers.fake_ha import Message
from helpers.wait import wait_until
from test_machine_chat import Env, chat_env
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


LIVE = {"text": "Room temperature", "panel": {"format": 1, "a2ui": CASES["live"]}}
SENSOR = "sensor.lounge_temp"
READ = {"read": {"entities": [SENSOR]}}


async def test_live_values_belong_to_the_chat_and_revision(env: Env) -> None:
    owner = await env.machine_agent(tools__ha=READ)
    other = await env.machine_agent(tools__ha=READ)
    post = await env.post(owner.id, LIVE)
    for agent, revision in ((other, 1), (owner, 2)):
        async with env.api.ws_connect(
            f"/api/agents/{agent.id}/machine/panel-values"
        ) as ws:
            await ws.send_json(
                [{"message": post["id"], "revision": revision, "component": "now"}]
            )
            assert (await ws.receive_json())["values"] == [None]


async def test_scope_loss_removes_state_and_cached_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ha_api, "HA_CALLS", 0)
    async with chat_env(tmp_path, all_routes=True) as env:
        agent = await env.machine_agent(tools__ha=READ)
        post = await env.post(agent.id, LIVE)
        ha = env.h.ha
        await ha.set_state(
            SENSOR, "20", {"friendly_name": "Room", "unit_of_measurement": "°C"}
        )
        await wait_until(
            lambda: bool((s := env.h.states.get(SENSOR)) and s.state == "20")
        )
        command = "history/history_during_period"
        started, resume = asyncio.Event(), asyncio.Event()

        async def changes(_ha: object, msg: Message) -> Message:
            if started.is_set():
                return {}
            started.set()
            await resume.wait()
            start = datetime.fromisoformat(msg["start_time"]).timestamp()
            readings = {1: "95", 2: "-1", 3: "unavailable"}
            return {
                SENSOR: [
                    {"s": readings.get(i, "19"), "lu": start + i} for i in range(300)
                ]
            }

        ha.handlers[command] = changes
        refs = [
            {"message": post["id"], "revision": 1, "component": c}
            for c in ("now", "day")
        ]
        async with env.api.ws_connect(
            f"/api/agents/{agent.id}/machine/panel-values"
        ) as ws:
            await ws.send_json(refs)
            state, history = (await ws.receive_json())["values"]
            assert state == {"name": "Room", "state": "20", "unit": "°C"}
            assert history["loading"]
            await wait_until(started.is_set)
            async with env.api.ws_connect(
                f"/api/agents/{agent.id}/machine/panel-values"
            ) as second:
                await second.send_json(refs[1:] * 7)
                initial = (await second.receive_json())["values"]
                assert initial[5]["loading"] and initial[6]["limit"]
                resume.set()
                frame = await ws.receive_json()
                assert frame["refs"] == refs[1:]
                points = frame["values"][0]["points"]
                assert len(points) <= 192
                assert [v for _, v in points][:5] == ["19", "95", "-1", None, "19"]
                assert (await second.receive_json())["values"][0]["points"] == points
            await ha.set_state(SENSOR, "21")
            frame = await ws.receive_json()
            assert frame["refs"] == refs[:1] and frame["values"][0]["state"] == "21"
            data = json.loads(agent.definition.model_dump_json())
            data["tools"]["ha"] = {}
            await env.h.agents.update(
                agent.id, AgentDefinition.from_json(json.dumps(data))
            )
            assert (await ws.receive_json())["values"] == [None, None]
            before = len(ha.commands_of(command))
            await ws.send_json(refs)
            assert (await ws.receive_json())["values"] == [None, None]
            assert len(ha.commands_of(command)) == before


async def test_meter_history_leaves_missing_hours_empty(tmp_path: Path) -> None:
    async with chat_env(tmp_path, all_routes=True) as env:
        agent = await env.machine_agent(tools__ha=READ)
        panel = deepcopy(CASES["live"])
        panel["createSurface"]["components"][-1]["hours"] = 48
        post = await env.post(
            agent.id, {"text": "Meter", "panel": {"format": 1, "a2ui": panel}}
        )
        ha = env.h.ha
        await ha.set_state(SENSOR, "20")
        await wait_until(lambda: env.h.states.get(SENSOR) is not None)
        hour = 3600000
        start = (int(time.time() // 3600) - 24) * hour
        ha.handlers["recorder/statistics_during_period"] = lambda _ha, _msg: {
            SENSOR: [
                {"start": start, "state": 10},
                {"start": start + 3 * hour, "state": 20},
            ]
        }
        async with env.api.ws_connect(
            f"/api/agents/{agent.id}/machine/panel-values"
        ) as ws:
            await ws.send_json(
                [{"message": post["id"], "revision": 1, "component": "day"}]
            )
            assert (await ws.receive_json())["values"][0]["loading"]
            graph = (await ws.receive_json())["values"][0]
            assert graph["measure"] == "state"
            assert graph["points"] == [
                [start, 10],
                [start + hour, None],
                [start + 3 * hour, 20],
            ]
            assert (await AuditLog(env.h.db).entries(agent.id))[0].origin == "panel"


async def test_busy_graph_keeps_its_five_second_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tick = asyncio.Event()
    now = 100

    def clock() -> float:
        tick.set()
        return now

    monkeypatch.setattr(panel_values, "monotonic", clock)
    async with chat_env(tmp_path, all_routes=True) as env:
        agent = await env.machine_agent(tools__ha=READ)
        post = await env.post(agent.id, LIVE)
        ha = env.h.ha
        await ha.set_state(SENSOR, "20")
        await wait_until(lambda: env.h.states.get(SENSOR) is not None)
        ha.handlers["history/history_during_period"] = lambda _ha, _msg: {
            SENSOR: [{"s": "20", "lu": time.time() - 60}]
        }
        async with env.api.ws_connect(
            f"/api/agents/{agent.id}/machine/panel-values"
        ) as ws:
            await ws.send_json(
                [{"message": post["id"], "revision": 1, "component": "day"}]
            )
            assert (await ws.receive_json())["values"][0]["loading"]
            assert (await ws.receive_json())["values"][0]["points"]
            for now in range(101, 111):
                tick.clear()
                await ha.set_state(SENSOR, str(now))
                await wait_until(tick.is_set)
            # End with a real frame so a missing heartbeat fails without a wait.
            await ha.remove_state(SENSOR)
            assert await ws.receive_str() == ""
            assert await ws.receive_str() == ""
            assert (await ws.receive_json())["values"] == [None]
