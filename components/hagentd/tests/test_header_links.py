"""The links of a machine agent in the header of its page (TASK-297.5,
design-machine section 5.7.9). The agent is not trusted: a link cannot run
code, leave the ports of the agent without an https address, or hide its
text."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp.test_utils import TestClient
from hagent_app.machine.header import (
    MAX_LABEL,
    HeaderError,
    parse,
)
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_ports import main as main  # noqa: PLC0414 - the fixture

type Http = TestClient[Any, Any]

SITE = {"label": "Weather", "url": "https://example.com/today?x=1#top"}
PORT = {"port": 8080, "mode": "ui", "title": "Graph", "path": "/start"}


async def _shown(main: Http, agent_id: str) -> list[dict[str, Any]]:
    """The links as the management UI gets them."""
    response = await main.get(f"/api/agents/{agent_id}/machine/header-links")
    assert response.status == 200
    found: list[dict[str, Any]] = (await response.json())["links"]
    return found


# ------------------------------------------------------------- the check


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "java\nscript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "blob:https://example.com/1",
        "file:///etc/passwd",
        "vbscript:x",
        "http://example.com",
        "//example.com",
        "/settings",
        "settings",
        "",
        "https:example.com",
        "https:/example.com",
        "https:///example.com",
        "https://",
        "https://user@example.com",
        "https://user:pass@example.com",
        "https://example.com@evil.example",
        "https://example.com\\@evil.example",
        "https://example.com\\evil",
        "https://example.com /x",
        " https://example.com",
        "https://example.com\n",
        "https://example.com/\tx",
        "https://example.com/\x00",
        'https://example.com/"onclick="x',
        "https://example.com/<b>",
        "https://ex\u0430mple.com",  # A Cyrillic letter.
        "https://example.com/\u202egnp",
        "https://example%2ecom",
        "https://[::1]/",
        "https://-a.example",
        "https://1.2/",
        "https://0x7f.1/",
        "https://2130706433/",
        "https://example.0x1/",
        "https://example.com:0/",
        "https://example.com:99999/",
        "https://example.com:x/",
        "https://xn--a/",
        "https://xn--/",
        "https://a.xn--a-.example/",
        "https://" + ".".join(["a" * 60] * 5) + "/",
        "https://example.com/" + "a" * 2000,
        42,
        None,
        ["https://example.com"],
    ],
)
def test_an_unsafe_address_is_refused(url: object) -> None:
    with pytest.raises(HeaderError) as refused:
        parse("a", {"label": "Site", "url": url})
    assert refused.value.code == "bad_request"


@pytest.mark.parametrize(
    "label",
    [
        "",
        "  ",
        "x" * (MAX_LABEL + 1),
        "two\nlines",
        "a\u2028b",
        "tab\there",
        "bell\x07",
        "turn\u202eed",
        "zero\u200bwidth",
        "\u2800",
        "\u3164",
        "\u115f",
        "\u1160",
        "\uffa0",
        "a\u034fb",
        "A\ufe00",
        "A\U000e0100",
        "A" + "\u0300" * 20,
        "q\u0323\u0307\u0301",
        "\u0301a",
        "\u2060",
        "\ue000",
        "\u0301",
        42,
        None,
    ],
)
def test_a_label_with_a_hidden_character_is_refused(label: object) -> None:
    with pytest.raises(HeaderError):
        parse("a", {**SITE, "label": label})


# ------------------------------------------------------------- the routes


async def test_a_link_to_a_port_follows_the_port(env: Env, main: Http) -> None:
    agent = await env.machine_agent()
    body = {"label": "Graph", "icon": "chart", "port": "graph"}
    # The port must be there, and it must be a page.
    status, refused = await env.call(agent.id, "PUT", "/header/links/g", body)
    assert (status, refused["error"]["code"]) == (400, "bad_request")
    await env.call(agent.id, "PUT", "/ports/graph", {**PORT, "mode": "api"})
    status, _ = await env.call(agent.id, "PUT", "/header/links/g", body)
    assert status == 400

    await env.call(agent.id, "PUT", "/ports/graph", PORT)
    status, link = await env.call(agent.id, "PUT", "/header/links/g", body)
    # The channel does not know the host of the operator.
    assert (status, link["path"], link["url"]) == (201, "/start", None)
    origin = await env.machine.origin_port(agent.id)
    (shown,) = await _shown(main, agent.id)
    assert shown["state"] == "active"
    assert shown["url"].endswith(f":{origin}/graph/start")
    assert shown["host"] is None

    await env.call(agent.id, "PUT", "/header/links/g", {**body, "path": "/week/all"})
    (shown,) = await _shown(main, agent.id)
    assert shown["url"].endswith(f":{origin}/graph/week/all")

    # The port is gone or is no page any more: the link stays, and it is off.
    await env.call(agent.id, "PUT", "/ports/graph", {**PORT, "mode": "api"})
    (shown,) = await _shown(main, agent.id)
    assert (shown["state"], shown["url"]) == ("off", None)
    await env.call(agent.id, "DELETE", "/ports/graph")
    (shown,) = await _shown(main, agent.id)
    assert (shown["state"], shown["url"]) == ("off", None)


async def test_a_link_is_of_one_agent(env: Env, main: Http) -> None:
    one = await env.machine_agent()
    two = await env.machine_agent(name="Two")
    await env.call(one.id, "PUT", "/ports/graph", PORT)
    await env.call(one.id, "PUT", "/header/links/site", SITE)
    # A port of another agent is no target.
    body = {"label": "Graph", "port": "graph"}
    status, _ = await env.call(two.id, "PUT", "/header/links/g", body)
    assert status == 400
    assert await _shown(main, two.id) == []
    status, _ = await env.call(two.id, "DELETE", "/header/links/site")
    assert status == 404
    assert len(await _shown(main, one.id)) == 1
    response = await main.get("/api/agents/nobody/machine/header-links")
    assert response.status == 404
