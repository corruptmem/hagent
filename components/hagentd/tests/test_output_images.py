"""TASK-272: the image outputs. The bytes go from the agent to a file of the app, and
from there to HA and to the management UI."""

from __future__ import annotations

import base64
import errno
import hashlib
import os
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import Agent
from hagent_app.outputs import images
from hagent_app.outputs.spec import (
    OutputValueError,
    check_platform_attributes,
    parse_spec,
)
from hagent_app.tools.stores import StoreError
from test_link import Env as LinkEnv
from test_link import command, receive
from test_link import env as link_env  # noqa: F401 - the fixture
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

PNG = b"\x89PNG\r\n\x1a\n" + b"one"
JPEG = b"\xff\xd8\xff\xe0" + b"two"
GIF = b"GIF89a" + b"three"
WEBP = b"RIFF\x04\x00\x00\x00WEBPVP8 "
PLOT = {"name": "Plot", "platform": "image"}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def _agent(env: Env, *keys: str, **changes: Any) -> Agent:
    agent = await env.machine_agent(**changes)
    for key in keys or ("plot",):
        status, _ = await env.call(agent.id, "PUT", f"/outputs/{key}", PLOT)
        assert status == 201
    return agent


async def _send(
    env: Env, agent: Agent, data: bytes, key: str = "plot", kind: str = "text/html"
) -> tuple[int, Any]:
    headers = {"Content-Type": kind}
    path = f"/outputs/{key}/image"
    return await env.call(agent.id, "PUT", path, data=data, headers=headers)


async def _row(env: Env, agent: Agent, key: str = "plot") -> dict[str, Any]:
    outputs = env.machine.outputs
    assert outputs is not None
    [row] = [o for o in await outputs.link_outputs(agent.id) if o["key"] == key]
    return row


def _files(root: Path) -> list[str]:
    folder = root / images.FOLDER
    return sorted(p.name for p in folder.rglob("*") if p.is_file())


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (PNG, "image/png"),
        (JPEG, "image/jpeg"),
        (GIF, "image/gif"),
        (WEBP, "image/webp"),
    ],
)
async def test_the_type_comes_from_the_bytes(
    env: Env, tmp_path: Path, data: bytes, kind: str
) -> None:
    agent = await _agent(env)
    status, answer = await _send(env, agent, data)
    value = {"sha256": _sha(data), "content_type": kind, "size": len(data)}
    assert (status, answer["changed"], answer["value"]) == (200, True, value)
    row = await _row(env, agent)
    assert (row["value"], row["value_at"]) == (value, answer["value_at"])
    assert _files(tmp_path) == [f"plot-{_sha(data)}"]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        b"<?xml version='1.0'?><svg/>",
        b"<html></html>",
        b"RIFF\x04\x00\x00\x00WAVE",
        b"%PDF-1.7",
        b" " + PNG,
    ],
)
async def test_another_type_is_refused(env: Env, tmp_path: Path, data: bytes) -> None:
    agent = await _agent(env)
    status, answer = await _send(env, agent, data, kind="image/png")
    assert (status, answer["error"]["code"]) == (400, "bad_request")
    assert (await _row(env, agent))["value"] is None
    assert _files(tmp_path) == []


async def test_the_size_limits(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    agent = await _agent(env, "a", "b")
    most = PNG + bytes(images.MAX_IMAGE_BYTES - len(PNG))
    assert (await _send(env, agent, most, "a"))[0] == 200
    status, answer = await _send(env, agent, most + b"x", "a")
    assert (status, answer["error"]["code"]) == (413, "too_large")
    # All images of the agent count, but not the one that the new one replaces.
    monkeypatch.setattr(images, "MAX_AGENT_BYTES", len(most) + len(JPEG))
    assert (await _send(env, agent, JPEG, "b"))[0] == 200
    status, answer = await _send(env, agent, PNG, "b")
    assert (status, answer["error"]["code"]) == (413, "too_large")
    assert (await _send(env, agent, most[:-1] + b"x", "a"))[0] == 200
    assert (await _row(env, agent, "b"))["value"]["sha256"] == _sha(JPEG)


async def test_equal_bytes_are_a_confirmation(env: Env, tmp_path: Path) -> None:
    agent = await _agent(env, guardrails={"max_output_changes": 1})
    _, first = await _send(env, agent, PNG)
    status, second = await _send(env, agent, PNG)
    assert (status, second["changed"]) == (200, False)
    assert (await _row(env, agent))["value_at"] == first["value_at"]
    # The file can be lost, for example after a restore. Then it comes back.
    path = tmp_path / images.FOLDER / agent.id / f"plot-{_sha(PNG)}"
    path.unlink()
    await _send(env, agent, PNG)
    assert path.read_bytes() == PNG
    # A new image is a change, and it counts against the rate.
    assert (await _send(env, agent, JPEG))[0] == 429


async def test_only_the_newest_image_stays(env: Env, tmp_path: Path) -> None:
    agent = await _agent(env, "a", "b")
    await _send(env, agent, PNG, "a")
    await _send(env, agent, PNG, "b")
    await _send(env, agent, JPEG, "a")
    assert _files(tmp_path) == sorted([f"a-{_sha(JPEG)}", f"b-{_sha(PNG)}"])
    assert (await env.call(agent.id, "DELETE", "/outputs/a"))[0] == 204
    assert _files(tmp_path) == [f"b-{_sha(PNG)}"]


async def test_a_failed_write_leaves_the_old_image(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hagent_app.outputs import history  # noqa: PLC0415 - patched below

    agent = await _agent(env)
    await _send(env, agent, PNG)

    def broken(*_args: Any, **_kw: Any) -> None:
        code, text = "unavailable", "no"
        raise StoreError(code, text)

    with monkeypatch.context() as patch:
        patch.setattr(history, "record", broken)
        assert (await _send(env, agent, JPEG))[0] == 502
    assert (await _row(env, agent))["value"]["sha256"] == _sha(PNG)
    assert _files(tmp_path) == [f"plot-{_sha(PNG)}"]


@pytest.mark.parametrize(
    ("number", "text"),
    [
        (errno.ENOSPC, "the disk of the app is full"),
        (errno.EIO, "the disk of the app does not take it"),
    ],
)
async def test_a_disk_that_takes_no_image(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int, text: str
) -> None:
    agent = await _agent(env)
    await _send(env, agent, PNG)
    before = await _row(env, agent)

    def broken(_handle: int) -> None:
        raise OSError(number, "no")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", broken)
        status, answer = await _send(env, agent, JPEG)
    assert (status, answer["error"]["code"]) == (502, "upstream_error")
    assert text in answer["error"]["message"]
    assert "The old image stays" in answer["error"]["message"]
    assert await _row(env, agent) == before
    assert _files(tmp_path) == [f"plot-{_sha(PNG)}"]
    assert (await _send(env, agent, JPEG))[0] == 200


async def test_other_routes_do_not_take_an_image(env: Env) -> None:
    agent = await _agent(env)
    value = {"sha256": _sha(PNG), "content_type": "text/html", "size": 1}
    for body in ({"value": value}, {"value": None}):
        status, _ = await env.call(agent.id, "POST", "/outputs/plot/value", body)
        assert status == 400
    many = {"values": {"plot": value}}
    assert (await env.call(agent.id, "POST", "/outputs/values", many))[0] == 400
    sensor = {"name": "S", "platform": "sensor"}
    await env.call(agent.id, "PUT", "/outputs/s", sensor)
    assert (await _send(env, agent, PNG, "s"))[0] == 400
    assert (await _send(env, agent, PNG, "none"))[0] == 404
    # Another agent cannot reach the output.
    other = await env.machine_agent()
    assert (await _send(env, other, PNG))[0] == 404


async def test_a_device_with_the_key_image_keeps_its_route(env: Env) -> None:
    """``PUT /outputs/devices/image`` makes a device, as before the image outputs. So
    no image output can have the key ``devices``."""
    agent = await env.machine_agent()
    device = {"name": "Camera"}
    status, row = await env.call(agent.id, "PUT", "/outputs/devices/image", device)
    assert (status, row["key"], row["name"]) == (201, "image", "Camera")
    status, answer = await env.call(agent.id, "PUT", "/outputs/devices", PLOT)
    assert (status, answer["error"]["code"]) == (400, "bad_request")
    assert "devices" in answer["error"]["message"]
    # Another platform can have the key, as before.
    sensor = {"name": "S", "platform": "sensor"}
    assert (await env.call(agent.id, "PUT", "/outputs/devices", sensor))[0] == 201


async def test_no_write_gives_an_image_an_access_token(env: Env) -> None:
    spec = parse_spec({**PLOT, "key": "plot"})
    with pytest.raises(OutputValueError, match="access_token"):
        check_platform_attributes(spec, {"access_token": "x"})
    agent = await _agent(env)
    await _send(env, agent, PNG)
    token = {"access_token": "x"}
    for path, body in (
        ("/outputs/plot/value", {"value": None, "attributes": token}),
        ("/outputs/values", {"values": {"plot": None}, "attributes": {"plot": token}}),
    ):
        assert (await env.call(agent.id, "POST", path, body))[0] == 400
    assert (await _row(env, agent))["attributes"] == {}


async def test_an_unavailable_image_keeps_its_value(env: Env) -> None:
    agent = await _agent(env)
    await _send(env, agent, PNG)
    body = {"available": False}
    assert (await env.call(agent.id, "POST", "/outputs/plot/value", body))[0] == 200
    row = await _row(env, agent)
    assert (row["available"], row["value"]["sha256"]) == (False, _sha(PNG))
    _, answer = await _send(env, agent, PNG)
    assert answer["changed"] is True
    assert "available" not in await _row(env, agent)


async def test_the_way_back_without_a_new_value(env: Env) -> None:
    """``{"available": true}`` alone, for the kinds that keep their value."""
    agent = await _agent(env)
    await _send(env, agent, PNG)
    bell = {"name": "Bell", "platform": "event", "event_types": ["ring"]}
    sensor = {"name": "S", "platform": "sensor"}
    await env.call(agent.id, "PUT", "/outputs/bell", bell)
    await env.call(agent.id, "PUT", "/outputs/s", sensor)
    for key in ("plot", "bell"):
        before = await _row(env, agent, key)
        path = f"/outputs/{key}/value"
        for available, changed in ((True, False), (False, True), (True, True)):
            body = {"available": available}
            status, answer = await env.call(agent.id, "POST", path, body)
            assert (status, answer["changed"]) == (200, changed)
        assert await _row(env, agent, key) == before
        bad = {"available": True, "attributes": {"a": 1}}
        assert (await env.call(agent.id, "POST", path, bad))[0] == 400
    # Another output loses its value, so it needs a new one.
    body = {"available": True}
    assert (await env.call(agent.id, "POST", "/outputs/s/value", body))[0] == 400
    assert (await env.call(agent.id, "POST", "/outputs/none/value", body))[0] in {
        400,
        404,
    }


async def test_the_management_route(env: Env) -> None:
    agent = await _agent(env, "plot", "empty")
    await _send(env, agent, PNG)
    base = f"/api/agents/{agent.id}/outputs"
    async with env.api.get(f"{base}/plot/image?sha256={_sha(PNG)}") as response:
        assert (response.status, await response.read()) == (200, PNG)
        headers = response.headers
    assert {
        name: headers[name]
        for name in (
            "Content-Type",
            "X-Content-Type-Options",
            "Content-Security-Policy",
            "Content-Disposition",
            "Cache-Control",
        )
    } == {
        "Content-Type": "image/png",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; frame-ancestors 'self'",
        "Content-Disposition": "inline",
        "Cache-Control": "private, no-cache",
    }
    other = await env.machine_agent()
    for path in (
        f"{base}/plot/image",
        f"{base}/plot/image?sha256={_sha(JPEG)}",
        f"{base}/empty/image?sha256={_sha(PNG)}",
        f"{base}/none/image?sha256={_sha(PNG)}",
        f"/api/agents/{other.id}/outputs/plot/image?sha256={_sha(PNG)}",
        f"/api/agents/{'0' * 32}/outputs/plot/image?sha256={_sha(PNG)}",
    ):
        async with env.api.get(path) as response:
            assert response.status == 404, path


# ------------------------------------------------------------- the link


async def _link_agent(env: LinkEnv, **changes: Any) -> Agent:
    agent = await env.agent(**changes)
    spec = parse_spec({**PLOT, "key": "plot"}).to_data()
    await env.outputs.create(agent.id, "output", spec)
    await env.outputs.set_image(agent.id, "plot", PNG, context_id="c")
    return agent


async def _ask(ws: aiohttp.ClientWebSocketResponse, **fields: Any) -> dict[str, Any]:
    return await command(ws, 7, "output_image", **fields)


async def test_ha_gets_the_bytes_with_a_command(link_env: LinkEnv) -> None:  # noqa: F811
    agent = await _link_agent(link_env)
    ws = await link_env.connect(revision=21)
    text = (await ws.receive_str()) or ""
    # The snapshot has the hash and not the bytes.
    assert _sha(PNG) in text
    assert base64.b64encode(PNG).decode() not in text
    good = {"agent_id": agent.id, "key": "plot", "sha256": _sha(PNG)}
    answer = await _ask(ws, **good)
    assert answer["data"] == {
        "sha256": _sha(PNG),
        "content_type": "image/png",
        "data": base64.b64encode(PNG).decode(),
    }
    for change, code in (
        ({"sha256": _sha(JPEG)}, "not_found"),
        ({"key": "../plot"}, "not_found"),
        ({"agent_id": "none"}, "not_found"),
        ({"sha256": None}, "invalid_message"),
    ):
        answer = await _ask(ws, **{**good, **change})
        assert answer["error"]["code"] == code


async def test_the_images_go_with_the_agent(
    link_env: LinkEnv,  # noqa: F811
    tmp_path: Path,
) -> None:
    agent = await _link_agent(link_env)
    kept = await _link_agent(link_env, name="Other")
    stray = tmp_path / images.FOLDER / agent.id / "plot-old.part"
    stray.write_bytes(b"x")
    # A start deletes the rest of a write that a stop of the app cut.
    await link_env.outputs.stop()
    await link_env.outputs.start(link_env.ctx)
    assert _files(tmp_path) == [f"plot-{_sha(PNG)}"] * 2
    await link_env.agents.delete(agent.id)
    await link_env.outputs.stop()
    assert [p.name for p in (tmp_path / images.FOLDER).iterdir()] == [kept.id]
    await link_env.outputs.start(link_env.ctx)


async def test_a_snapshot_is_the_same_in_each_connection(link_env: LinkEnv) -> None:  # noqa: F811
    await _link_agent(link_env)
    ws = await link_env.connect(revision=20)
    assert (await receive(ws))["agents"][0]["outputs"] == []
