"""Approval requests of chat turns (task-23).

A tool call of a chat turn that needs approval waits in the chat. These
tests prove:

- the notifier never sends or clears anything for it;
- only an approver, named by ``X-Remote-User-Id`` from a trusted peer, can
  accept it through ``POST api/approvals/{id}/answer``;
- the body never names the approver;
- a notification action never answers it;
- expiry, the re-check after accept and the answer records apply as for
  other requests, and the approvals list shows it.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import Agent
from hagent_app.approvals.service import ACTION_EVENT
from hagent_app.http import HttpServer
from hagent_app.router import store as router_store
from hagent_app.router.models import InvocationRequest
from hagent_app.tools import ToolContext, ToolResult
from helpers.fake_ha import APP_USER_ID
from helpers.wait import wait_until
from test_approvals import (
    APPROVER,
    CALL,
    OTHER,
    Env,
    _narrowed,
    approval_env,
    light_calls,
    notify_calls,
)


async def chat_invocation(env: Env, agent: Agent, source: str = "chat") -> str:
    """Write the invocation row of a chat message, as the router does."""
    invocation_id = uuid.uuid4().hex
    request = InvocationRequest(
        agent.id, source, text="hello", conversation_id=uuid.uuid4().hex
    )
    await env.h.db.run(
        lambda c: router_store.insert(c, invocation_id, request, status="running")
    )
    return invocation_id


def start_chat_call(
    env: Env, agent: Agent, invocation_id: str, source: str = "chat"
) -> asyncio.Task[ToolResult]:
    ctx = ToolContext(agent, invocation_id=invocation_id, source=source)
    return asyncio.create_task(env.h.executor.execute(ctx, "ha.call_service", CALL))


async def pending(env: Env) -> Any:
    service = env.approvals.service()
    await wait_until(lambda: bool(service._waiters))
    [record] = await service.list_requests(status="pending")
    return record


@asynccontextmanager
async def chat_api(
    tmp_path: Path, **options: Any
) -> AsyncIterator[tuple[Env, str, aiohttp.ClientSession]]:
    async with approval_env(tmp_path, **options) as env:
        http = HttpServer()
        http.add_routes(env.approvals.routes())
        await http.start(env.ctx)
        try:
            async with aiohttp.ClientSession() as session:
                yield env, f"http://127.0.0.1:{http.port}/api/approvals", session
        finally:
            await http.stop()


async def test_chat_request_never_reaches_the_notifier(tmp_path: Path) -> None:
    async with approval_env(tmp_path, timeout_seconds=0.4) as env:
        agent = await env.agent()
        invocation_id = await chat_invocation(env, agent)
        task = start_chat_call(env, agent, invocation_id)
        record = await pending(env)
        assert record.channel == "chat"
        assert record.invocation_id == invocation_id
        assert record.approvers == [APPROVER]
        result = await task
        # The request expires as other requests do.
        assert result.error_code == "approval_timeout"
        assert light_calls(env.ha) == []
        # No send and no clear: no phone ever gets a chat request.
        assert notify_calls(env.ha) == []
        assert (await env.record(record.id)).status == "timeout"


async def test_non_chat_request_still_goes_to_the_notifier(tmp_path: Path) -> None:
    async with approval_env(tmp_path, timeout_seconds=0.4) as env:
        agent = await env.agent()
        invocation_id = await chat_invocation(env, agent, source="invoke")
        task = start_chat_call(env, agent, invocation_id, source="invoke")
        await env.sent()
        record = await env.record()
        assert record.channel == "notify"
        assert (await task).error_code == "approval_timeout"


async def test_approver_accepts_in_the_chat(tmp_path: Path) -> None:
    async with chat_api(tmp_path, dev_trust_user_header=True) as (env, base, session):
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        async with session.get(
            f"{base}/{record.id}", headers={"X-Remote-User-Id": APPROVER}
        ) as resp:
            body = await resp.json()
        assert body["channel"] == "chat"
        assert body["can_answer"] is True
        async with session.post(
            f"{base}/{record.id}/answer",
            json={"decision": "accept"},
            headers={"X-Remote-User-Id": APPROVER},
        ) as resp:
            assert resp.status == 200
        result = await task
        assert result.ok, result.error
        assert len(light_calls(env.ha)) == 1
        done = await env.record(record.id)
        assert done.status == "accepted"
        assert done.answered_by == APPROVER
        assert done.answered_via == "api"
        assert notify_calls(env.ha) == []
        answers = await env.approvals.service().answers(record.id)
        assert [(a["user_id"], a["outcome"]) for a in answers] == [
            (APPROVER, "applied")
        ]


@pytest.mark.parametrize(
    ("headers", "body", "code"),
    [
        # No header: no user, also when the body names an approver.
        ({}, {"decision": "accept", "user_id": APPROVER}, "no_user"),
        ({}, {"decision": "accept", "answered_by": APPROVER}, "no_user"),
        # A user who is not an approver.
        ({"X-Remote-User-Id": OTHER}, {"decision": "accept"}, "not_approver"),
        # The body never replaces the header.
        (
            {"X-Remote-User-Id": OTHER},
            {"decision": "accept", "user_id": APPROVER},
            "not_approver",
        ),
        # The HA user of the app itself.
        ({"X-Remote-User-Id": APP_USER_ID}, {"decision": "accept"}, "not_approver"),
    ],
)
async def test_chat_refuses_non_approvers(
    tmp_path: Path, headers: dict[str, str], body: dict[str, Any], code: str
) -> None:
    async with chat_api(
        tmp_path,
        dev_trust_user_header=True,
        approvers=[APPROVER, APP_USER_ID],
        timeout_seconds=1,
    ) as (env, base, session):
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        async with session.post(
            f"{base}/{record.id}/answer", json=body, headers=headers
        ) as resp:
            assert resp.status == 403
            assert (await resp.json())["error"]["code"] == code
        assert (await task).error_code == "approval_timeout"
        assert light_calls(env.ha) == []
        assert (await env.record(record.id)).answered_by is None


async def test_header_from_an_untrusted_peer_is_ignored(tmp_path: Path) -> None:
    # The test client connects from 127.0.0.1, not from the Supervisor. With
    # the development flag off, the API does not trust its header.
    async with chat_api(tmp_path, dev_trust_user_header=False, timeout_seconds=1) as (
        env,
        base,
        session,
    ):
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        async with session.post(
            f"{base}/{record.id}/answer",
            json={"decision": "accept", "user_id": APPROVER},
            headers={"X-Remote-User-Id": APPROVER},
        ) as resp:
            assert resp.status == 403
            assert (await resp.json())["error"]["code"] == "no_user"
        assert (await task).error_code == "approval_timeout"
        assert light_calls(env.ha) == []


async def test_notification_action_never_answers_a_chat_request(
    tmp_path: Path,
) -> None:
    async with approval_env(tmp_path, timeout_seconds=0.5) as env:
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        await env.ha.fire_event(
            ACTION_EVENT,
            {"action": f"HAGENT_ACCEPT_{record.id}"},
            context={"user_id": APPROVER},
        )
        assert (await task).error_code == "approval_timeout"
        assert light_calls(env.ha) == []
        answers = await env.answers(1)
        assert [(a["via"], a["outcome"]) for a in answers] == [
            ("notification", "not_approver")
        ]


async def test_answer_after_expiry_is_late(tmp_path: Path) -> None:
    async with approval_env(tmp_path, timeout_seconds=0.2) as env:
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        assert (await task).error_code == "approval_timeout"
        outcome = await env.approvals.service().answer(
            record.id, "accept", APPROVER, "api"
        )
        assert outcome == "late"
        assert light_calls(env.ha) == []


async def test_accept_after_a_definition_change_is_stale(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        # A new version of the definition arrives during the wait.
        changed = await env.h.agents.update(agent.id, _narrowed(agent))
        assert changed.version != agent.version
        outcome = await env.approvals.service().answer(
            record.id, "accept", APPROVER, "api"
        )
        assert outcome == "applied"
        result = await task
        assert result.error_code == "approval_stale"
        assert light_calls(env.ha) == []
        assert "not run" in ((await env.record(record.id)).reason or "")


async def test_accept_after_the_agent_is_turned_off_is_stale(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        await env.h.agents.set_enabled(agent.id, False)
        await env.approvals.service().answer(record.id, "accept", APPROVER, "api")
        assert (await task).error_code == "approval_stale"
        assert light_calls(env.ha) == []


async def test_chat_request_without_approvers_fails_closed(tmp_path: Path) -> None:
    async with approval_env(tmp_path, approvers=[]) as env:
        agent = await env.agent()
        result = await start_chat_call(env, agent, await chat_invocation(env, agent))
        assert result.error_code == "approval_unavailable"
        assert light_calls(env.ha) == []


async def test_approvals_list_shows_chat_requests(tmp_path: Path) -> None:
    async with chat_api(tmp_path, dev_trust_user_header=True) as (env, base, session):
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        async with session.get(f"{base}?status=pending") as resp:
            [item] = (await resp.json())["approvals"]
        assert item["id"] == record.id
        assert item["channel"] == "chat"
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert (await env.record(record.id)).status == "cancelled"
        assert notify_calls(env.ha) == []
