"""TASK-293.5: the operator can permit tools of the model provider for one agent. The
relay reads the list of the agent and its egress list, and the cost has the searches."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from hagent_app.common.egress_hosts import parse_entry
from hagent_app.json_fields import MAX_SEARCHES
from hagent_app.machine.bodies import MAX_ANSWER_BYTES
from hagent_app.machine.channel import ChannelServices
from hagent_app.providers.provider_tools import ProviderAccess

# These names are fixtures.
from test_machine_models import (  # noqa: F401
    KEYS,
    Env,
    _chat_reply,
    _json,
    make_env,
    place,
)
from test_machine_relay_fields import (
    ANTHROPIC,
    OPENAI_CHAT,
    OPENAI_DECISIONS,
    OPENAI_RESPONSES,
    ROUTED_CHAT,
    ROUTED_RESPONSES,
    SURFACES,
    _message,
)

type MakeEnv = Callable[..., Awaitable[Env]]

HOST = "media.example"
URL = f"https://{HOST}/a.png"
SEARCH = {
    OPENAI_RESPONSES: {"type": "web_search"},
    ROUTED_RESPONSES: {"type": "openrouter:web_search"},
    ROUTED_CHAT: {"type": "openrouter:web_search"},
    ANTHROPIC: {"type": "web_search_20250305", "name": "web_search"},
}
_ROUTED = {"type": "openrouter:web_search"}


def _routed(**parameters: Any) -> dict[str, Any]:
    return {"tools": [{**_ROUTED, "parameters": parameters}]}


MCP = {
    OPENAI_RESPONSES: {
        "tools": [{"type": "mcp", "server_label": "s", "server_url": URL}]
    },
    ANTHROPIC: {
        "mcp_servers": [{"type": "url", "name": "s", "url": URL}],
        "tools": [{"type": "mcp_toolset", "mcp_server_name": "s"}],
    },
}
MEDIA = {
    OPENAI_CHAT: _message("messages", {"type": "image_url", "image_url": {"url": URL}}),
    ROUTED_CHAT: _message("messages", {"type": "video_url", "video_url": {"url": URL}}),
    OPENAI_RESPONSES: _message("input", {"type": "input_file", "file_url": URL}),
    ANTHROPIC: _message(
        "messages", {"type": "image", "source": {"type": "url", "url": URL}}
    ),
    OPENAI_DECISIONS: _message("input", {"type": "input_image", "image_url": URL}),
}


async def _env(
    make: MakeEnv, tools: Sequence[str] = (), hosts: Sequence[str] = (), **options: Any
) -> Env:
    env = await make(
        **{"anthropic_api_key": KEYS[2], "agent_daily_budget_usd": 50.0, **options}
    )
    env.upstream.reply = lambda _r: _json(200, _chat_reply())

    async def access(_agent_id: str) -> ProviderAccess:
        return ProviderAccess(frozenset(tools), tuple(map(parse_entry, hosts)))

    relay = env.providers.component.relay()
    relay.provider_access = access
    env.server._services = ChannelServices(relay=lambda: relay)
    return env


async def _ask(
    env: Env, form: str, extra: dict[str, Any], headers: dict[str, str] | None = None
) -> tuple[int, str]:
    path, _, body = SURFACES[form]
    status, raw, _ = await env.call("POST", path, {**body, **extra}, headers)
    if status == 200:
        return status, ""
    assert status == 403, raw
    assert env.upstream.seen == []
    assert await env.rows() == []
    return status, str(json.loads(raw)["error"]["message"])


# ------------------------------------------------------------- the permission


@pytest.mark.parametrize("form", SEARCH)
async def test_a_web_search_needs_the_permission(make_env: MakeEnv, form: str) -> None:
    extra = {"tools": [SEARCH[form]]}
    closed = await _env(make_env, ("mcp", "media_url"), ("*.example.com:443",))
    status, text = await _ask(closed, form, extra)
    assert status == 403
    assert "'tools[0]'" in text
    assert "web_search" in text
    env = await _env(make_env, ("web_search",))
    assert await _ask(env, form, extra) == (200, "")


@pytest.mark.parametrize(
    ("kind", "form", "extra"),
    [("mcp", form, extra) for form, extra in MCP.items()]
    + [("media_url", form, extra) for form, extra in MEDIA.items()],
)
async def test_a_host_needs_the_permission_and_the_egress_list(
    make_env: MakeEnv, kind: str, form: str, extra: dict[str, Any]
) -> None:
    others = {"web_search", "mcp", "media_url"} - {kind}
    env = await _env(make_env, tuple(others), (f"{HOST}:443",))
    assert (await _ask(env, form, extra))[0] == 403
    for hosts in ((), (f"{HOST}:80",), ("other.example:443",), (f"*.{HOST}:443",)):
        env = await _env(make_env, (kind,), hosts)
        status, text = await _ask(env, form, extra)
        assert status == 403
        assert f"{HOST}:443" in text
        assert "egress" in text
    env = await _env(make_env, (kind,), (f"{HOST}:443",))
    assert await _ask(env, form, extra) == (200, "")


@pytest.mark.parametrize(
    ("form", "extra", "field"),
    [
        # The provider names no price, or the app cannot count the use.
        (OPENAI_RESPONSES, {"tools": [{"type": "web_search_preview"}]}, "tools[0]"),
        (OPENAI_RESPONSES, {"tools": [{"type": "code_interpreter"}]}, "tools[0]"),
        (OPENAI_RESPONSES, {"tools": [{"type": "image_generation"}]}, "tools[0]"),
        (ROUTED_RESPONSES, {"tools": [{"type": "web_search"}]}, "tools[0]"),
        (ROUTED_CHAT, {"tools": [{"type": "openrouter:web_fetch"}]}, "tools[0]"),
        (ROUTED_CHAT, {"plugins": [{"id": "web"}]}, "plugins"),
        *(
            (form, _routed(**{name: value}), f"tools[0].parameters.{name}")
            for form in (ROUTED_CHAT, ROUTED_RESPONSES)
            for name, value in (
                # A price for each result.
                ("engine", "firecrawl"),
                # No limit for the searches of each provider.
                ("engine", "native"),
                ("allow_uncapped_native", True),
                ("x_search", {}),
                ("mode", "new"),
                ("max_results", 26),
                ("new_option", None),
            )
        ),
        (ROUTED_CHAT, {"tools": [{**_ROUTED, "parameters": 1}]}, "tools[0].parameters"),
        (ROUTED_CHAT, {"tools": [{**_ROUTED, "engine": "exa"}]}, "tools[0].engine"),
        # One limit for the whole call.
        (ANTHROPIC, {"tools": [SEARCH[ANTHROPIC]] * 2}, "tools[1]"),
        (ROUTED_CHAT, {"tools": [_ROUTED] * 2}, "tools[1]"),
        (ANTHROPIC, {"tools": [{"type": "web_fetch_20250910"}]}, "tools[0]"),
        (ANTHROPIC, {"tools": [{"type": "code_execution_20250825"}]}, "tools[0]"),
        (
            OPENAI_RESPONSES,
            {"model": "openai/gpt-4o-mini", "tools": [{"type": "web_search"}]},
            "tools[0]",
        ),
        # The limit of the searches is on the tools of the request itself.
        (
            OPENAI_RESPONSES,
            {
                "tools": [
                    {
                        "type": "namespace",
                        "name": "n",
                        "tools": [{"type": "web_search"}],
                    }
                ]
            },
            "tools[0].tools[0]",
        ),
        (OPENAI_CHAT, {"model": "openai/gpt-5-search-api"}, None),
        # The host of the server is not in the request, or not only that one.
        (
            OPENAI_RESPONSES,
            {"tools": [{"type": "mcp", "connector_id": "connector_x"}]},
            "tools[0]",
        ),
        (
            OPENAI_RESPONSES,
            {"tools": [{"type": "mcp", "server_url": URL, "tunnel_id": "t"}]},
            "tools[0]",
        ),
        (
            ROUTED_RESPONSES,
            {"tools": [{"type": "mcp", "server_url": URL}]},
            "tools[0]",
        ),
        (
            OPENAI_RESPONSES,
            {"tools": [{"type": "mcp", "server_url": f"http://{HOST}/"}]},
            "tools[0]",
        ),
        # The second finding is not permitted.
        (
            OPENAI_RESPONSES,
            {
                "tools": [{"type": "web_search"}],
                **_message(
                    "input",
                    {"type": "input_image", "image_url": URL},
                    {"type": "input_image", "image_url": "https://b.example/a.png"},
                ),
            },
            "input[0].content[1].image_url",
        ),
    ],
)
async def test_a_request_stays_closed_with_each_permission(
    make_env: MakeEnv, form: str, extra: dict[str, Any], field: str | None
) -> None:
    env = await _env(make_env, ("web_search", "mcp", "media_url"), (f"{HOST}:443",))
    status, text = await _ask(env, form, extra)
    assert status == 403
    assert field is None or repr(field) in text


async def test_an_approval_and_the_choice_of_a_server_pass(make_env: MakeEnv) -> None:
    env = await _env(make_env, ("mcp",), (f"{HOST}:443",))
    extra = {
        **MCP[OPENAI_RESPONSES],
        "tool_choice": {"type": "mcp", "server_label": "s"},
        "input": [
            {
                "type": "mcp_approval_response",
                "approval_request_id": "m",
                "approve": True,
            }
        ],
    }
    assert await _ask(env, OPENAI_RESPONSES, extra) == (200, "")


# ----------------------------------------------- the limit and the reservation


@pytest.mark.parametrize("asked", [None, 3, 500, "x"])
async def test_the_searches_of_a_call_have_a_limit(
    make_env: MakeEnv, asked: Any
) -> None:
    env = await _env(make_env, ("web_search",))
    wanted = 3 if asked == 3 else MAX_SEARCHES
    for form in (OPENAI_RESPONSES, ROUTED_RESPONSES, ROUTED_CHAT):
        extra: dict[str, Any] = {"tools": [SEARCH[form]]}
        if asked is not None:
            extra["max_tool_calls"] = asked
        assert (await _ask(env, form, extra))[0] == 200
        sent = env.upstream.body()
        assert sent["max_tool_calls"] == wanted
        if form != OPENAI_RESPONSES:
            assert sent["tools"][0]["parameters"]["max_uses"] == wanted
    tool = dict(SEARCH[ANTHROPIC])
    if asked is not None:
        tool["max_uses"] = asked
    other = {"name": "f", "input_schema": {"type": "object"}}
    assert (await _ask(env, ANTHROPIC, {"tools": [other, tool]}))[0] == 200
    sent = env.upstream.body()
    assert sent["tools"] == [other, {**tool, "max_uses": wanted}]
    assert "max_tool_calls" not in sent


@pytest.mark.parametrize(
    ("form", "fee"),
    [(OPENAI_RESPONSES, "0.01"), (ANTHROPIC, "0.01"), (ROUTED_CHAT, "0.03")],
)
async def test_the_reservation_has_the_fee_of_the_searches(
    make_env: MakeEnv, form: str, fee: str
) -> None:
    env = await _env(make_env, ("web_search",))
    limit = {"max_tokens": 100} if form != OPENAI_RESPONSES else {}
    limit = limit or {"max_output_tokens": 100}
    plain = {"tools": [{"type": "function", "name": "f", "function": {"name": "f"}}]}
    if form == ANTHROPIC:
        plain = {"tools": [{"name": "f", "input_schema": {}}]}
    for extra in (plain, {"tools": [SEARCH[form]]}):
        assert (await _ask(env, form, {**limit, **extra}))[0] == 200
    small, large = [Decimal(r["reserved_pusd"]) / 10**12 for r in await env.rows()]
    assert abs(large - small - MAX_SEARCHES * Decimal(fee)) < Decimal("0.001")


# ------------------------------------------------------------------ the cost


@pytest.mark.parametrize("form", SEARCH)
async def test_over_limit_reply_charges_the_search_limit(
    make_env: MakeEnv, form: str
) -> None:
    env = await _env(make_env, ("web_search",))
    path, _, body = SURFACES[form]
    tool: dict[str, Any] = dict(SEARCH[form])
    request = {**body, "tools": [tool]}
    if form == ANTHROPIC:
        tool["max_uses"] = 2
    else:
        request["max_tool_calls"] = 2
    data = b'"' + b"x" * (MAX_ANSWER_BYTES - 1) + b'"'
    env.upstream.reply = lambda _r: httpx2.Response(200, content=data)
    status, _, _ = await env.call("POST", path, request)
    assert status == 413
    [row] = await env.rows()
    assert (row["cost_source"], row["web_searches"]) == ("estimated", 2)
    fee = 3 * 10**10 if form in {ROUTED_CHAT, ROUTED_RESPONSES} else 10**10
    assert 2 * fee <= row["cost_pusd"] < 3 * fee
    assert row["cost_pusd"] <= row["reserved_pusd"]
    assert await env.providers.reservations() == 0


async def test_the_cost_of_openrouter_has_its_searches(make_env: MakeEnv) -> None:
    env = await _env(make_env, ("web_search",))
    reply = _chat_reply(cost=0.0312)
    reply["usage"]["server_tool_use_details"] = {"web_search_requests": 3}
    env.upstream.reply = lambda _r: _json(200, reply)
    assert (await _ask(env, ROUTED_CHAT, {"tools": [SEARCH[ROUTED_CHAT]]}))[0] == 200
    [row] = await env.rows()
    assert (row["web_searches"], row["cost_source"]) == (3, "provider")
    assert row["cost_pusd"] == 312 * 10**8
    # The app knows only the highest price of a search, so it computes no cost.
    assert row["computed_cost_pusd"] is None
    assert row["drift"] is None
