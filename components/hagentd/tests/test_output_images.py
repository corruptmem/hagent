"""TASK-272: the image outputs. The bytes go from the agent to a file of the app, and
from there to HA and to the management UI."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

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
