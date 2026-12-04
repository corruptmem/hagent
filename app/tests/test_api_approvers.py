"""API-only approvers (TASK-144).

An API-only approver is an HA user in ``api_approvers``. It answers only
through the management API, for example as the HA user of an automation
client. These tests prove:

- it can answer a held call, a chat request, an asynchronous call and a
  question through the API, and the record names it;
- a notification action of it has no effect (``not_approver``);
- the notifier never sends to it, and it makes no delivery problem;
- a request with only API-only approvers waits for an answer and does not
  fail for a missing notification;
- a removal from the settings stops its answers at once, also for pending
  requests;
- an addition to the settings lets it answer at once, also requests that
  were pending before the change (TASK-149);
- the app's own HA user in the list never counts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hagent_app.approvals import ApprovalsConfig
from hagent_app.approvals.questions import check_answer
from hagent_app.approvals.service import Filed
from hagent_app.config import Config, ConfigError
from hagent_app.settings import SettingsComponent
from hagent_app.settings.model import ApprovalSettings
from helpers.fake_ha import APP_USER_ID
from helpers.wait import wait_until
from pydantic import ValidationError
from test_approvals import (
    APPROVER,
    CALL,
    SERVICE,
    Env,
    approval_env,
    delivery_events,
    light_calls,
    notify_calls,
)
from test_chat_approvals import chat_api, chat_invocation, pending, start_chat_call
from test_operator_requests import call_deferred

AUTOMATION = "d" * 32
QUESTION = {
    "question": "Which room first?",
    "options": [
        {"label": "Kitchen", "description": None},
        {"label": "Hall", "description": None},
    ],
    "multi_select": False,
    "allow_text": True,
}


async def ask(env: Env) -> str:
    agent = await env.agent()
    filed = await env.approvals.service().ask(
        agent_id=agent.id,
        agent_version=agent.version,
        agent_name=agent.name,
        invocation_id="inv-1",
        origin="turn",
        tool_call_id="call-1",
        question=QUESTION,
    )
    assert isinstance(filed, Filed)
    return filed.request_id


async def waiting(env: Env) -> str:
    service = env.approvals.service()
    await wait_until(lambda: bool(service._waiters))
    [request_id] = service._waiters
    return request_id


async def test_api_only_approver_answers_a_held_call(tmp_path: Path) -> None:
    async with approval_env(tmp_path, api_approvers=[AUTOMATION]) as env:
        service = env.approvals.service()
        assert service.current_approvers() == {APPROVER, AUTOMATION}
        assert service.phone_approvers() == {APPROVER}
        await wait_until(lambda: service.known_delivery_problems is not None)
        assert service.delivery_problems == ()

        task = env.start_call(await env.agent())
        await env.sent()
        # Only the phone of the human approver gets the notification.
        assert [c["service"] for c in notify_calls(env.ha, clear=False)] == [SERVICE]
        record = await env.record()
        assert sorted(record.approvers) == sorted([APPROVER, AUTOMATION])
        # A phone answer comes only from a phone approver.
        assert await service.answer(
            record.id, "accept", AUTOMATION, "notification"
        ) == ("not_approver")
        assert await service.answer(record.id, "accept", AUTOMATION, "api") == "applied"
        result = await task
        assert result.ok, result.error
        assert len(light_calls(env.ha)) == 1
        done = await env.record(record.id)
        assert done.answered_by == AUTOMATION
        assert done.answered_via == "api"
        answers = await service.answers(record.id)
        assert [(a["user_id"], a["via"], a["outcome"]) for a in answers] == [
            (AUTOMATION, "notification", "not_approver"),
            (AUTOMATION, "api", "applied"),
        ]
        assert service.delivery_problems == ()


async def test_only_api_only_approvers_wait_without_a_notification(
    tmp_path: Path,
) -> None:
    async with approval_env(
        tmp_path, phone=False, approvers=[], api_approvers=[AUTOMATION]
    ) as env:
        service = env.approvals.service()
        await wait_until(lambda: service.known_delivery_problems is not None)
        assert await service.check_delivery() == ()
        notice = await service.notice("t1", "Title", "Text")
        assert notice.problems == ()

        task = env.start_call(await env.agent())
        request_id = await waiting(env)
        assert (await env.record(request_id)).status == "pending"
        assert await service.answer(request_id, "accept", AUTOMATION, "api") == (
            "applied"
        )
        assert (await task).ok
        assert notify_calls(env.ha) == []
        assert service.delivery_problems == ()


async def test_api_only_approver_answers_a_chat_request(tmp_path: Path) -> None:
    async with chat_api(
        tmp_path, api_approvers=[AUTOMATION], dev_trust_user_header=True
    ) as (env, base, session):
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        headers = {"X-Remote-User-Id": AUTOMATION}
        async with session.get(f"{base}/{record.id}", headers=headers) as resp:
            assert (await resp.json())["can_answer"] is True
        async with session.post(
            f"{base}/{record.id}/answer", json={"decision": "accept"}, headers=headers
        ) as resp:
            assert resp.status == 200
            assert (await resp.json())["answered_by"] == AUTOMATION
        assert (await task).ok
        assert notify_calls(env.ha) == []


async def test_api_only_approver_answers_a_question(tmp_path: Path) -> None:
    async with approval_env(
        tmp_path, phone=False, approvers=[], api_approvers=[AUTOMATION]
    ) as env:
        service = env.approvals.service()
        request_id = await ask(env)
        record = await env.record(request_id)
        assert record.targets == []
        assert record.problems == []
        assert notify_calls(env.ha) == []
        answer = check_answer(record.question, ["Hall"], None)
        assert await service.answer_question(
            request_id, answer, AUTOMATION, "notification"
        ) == ("not_approver")
        assert await service.answer(
            request_id, "reject", AUTOMATION, "notification"
        ) == ("not_approver")
        assert await service.answer_question(request_id, answer, AUTOMATION, "api") == (
            "applied"
        )
        done = await env.record(request_id)
        assert done.status == "answered"
        assert done.answered_by == AUTOMATION
        assert service.delivery_problems == ()


async def test_removal_stops_the_answers_of_pending_requests(tmp_path: Path) -> None:
    settings = SettingsComponent()
    async with approval_env(tmp_path, settings=settings) as env:
        await settings.service().update(
            {
                "approvals": {
                    "approvers": [APPROVER],
                    "api_approvers": [AUTOMATION],
                    "notify_services": {},
                    "timeout_seconds": 0.5,
                }
            }
        )
        service = env.approvals.service()
        assert AUTOMATION in service.current_approvers()
        question = await ask(env)
        task = env.start_call(await env.agent())
        held = await waiting(env)

        await settings.service().update(
            {
                "approvals": {
                    "approvers": [APPROVER],
                    "api_approvers": [],
                    "notify_services": {},
                    "timeout_seconds": 0.5,
                }
            }
        )
        assert AUTOMATION not in service.current_approvers()
        assert await service.answer(held, "accept", AUTOMATION, "api") == (
            "not_approver"
        )
        answer = check_answer((await env.record(question)).question, ["Hall"], None)
        assert await service.answer_question(question, answer, AUTOMATION, "api") == (
            "not_approver"
        )
        assert (await task).error_code == "approval_timeout"
        assert light_calls(env.ha) == []
        assert (await env.record(question)).status == "pending"


async def test_an_approver_added_later_answers_pending_requests(
    tmp_path: Path,
) -> None:
    """The answer check uses the settings of that moment, not the list that
    the request stored at its creation (TASK-149)."""
    settings = SettingsComponent()
    async with chat_api(tmp_path, settings=settings, dev_trust_user_header=True) as (
        env,
        base,
        session,
    ):
        await settings.service().update(
            {
                "approvals": {
                    "approvers": [APPROVER],
                    "notify_services": {},
                    "timeout_seconds": 5.0,
                }
            }
        )
        service = env.approvals.service()
        agent = await env.agent()
        question = await ask(env)
        later = await call_deferred(env, agent)
        assert later.error_code == "approval_pending"
        task = env.start_call(agent)
        held = await waiting(env)
        [async_call] = [
            r.id
            for r in await service.list_requests(
                status="pending", agent_id=None, limit=10
            )
            if r.mode == "async" and r.kind == "call"
        ]
        headers = {"X-Remote-User-Id": AUTOMATION}
        for request_id in (question, async_call, held):
            async with session.get(f"{base}/{request_id}", headers=headers) as resp:
                assert (await resp.json())["can_answer"] is False

        await settings.service().update(
            {
                "approvals": {
                    "approvers": [APPROVER],
                    "api_approvers": [AUTOMATION],
                    "notify_services": {},
                    "timeout_seconds": 5.0,
                }
            }
        )
        async with session.get(f"{base}?status=pending", headers=headers) as resp:
            assert (await resp.json())["can_answer"] is True
        for request_id in (question, async_call, held):
            # The stored list is a record only. It does not decide.
            assert (await env.record(request_id)).approvers == [APPROVER]
            async with session.get(f"{base}/{request_id}", headers=headers) as resp:
                assert (await resp.json())["can_answer"] is True
        # Phone answers still come only from the phone approvers.
        assert await service.answer(held, "accept", AUTOMATION, "notification") == (
            "not_approver"
        )
        async with session.post(
            f"{base}/{held}/answer", json={"decision": "accept"}, headers=headers
        ) as resp:
            assert resp.status == 200
            assert (await resp.json())["answered_by"] == AUTOMATION
        assert (await task).ok
        assert await service.answer(async_call, "reject", AUTOMATION, "api") == (
            "applied"
        )
        answer = check_answer((await env.record(question)).question, ["Hall"], None)
        assert await service.answer_question(question, answer, AUTOMATION, "api") == (
            "applied"
        )
        assert (await env.record(async_call)).answered_by == AUTOMATION
        assert (await env.record(question)).answered_by == AUTOMATION


async def test_removal_stops_the_answers_of_chat_requests(tmp_path: Path) -> None:
    settings = SettingsComponent()
    async with approval_env(tmp_path, settings=settings, timeout_seconds=0.5) as env:
        await settings.service().update(
            {
                "approvals": {
                    "approvers": [APPROVER],
                    "api_approvers": [AUTOMATION],
                    "notify_services": {},
                    "timeout_seconds": 0.5,
                }
            }
        )
        agent = await env.agent()
        task = start_chat_call(env, agent, await chat_invocation(env, agent))
        record = await pending(env)
        await settings.service().update(
            {
                "approvals": {
                    "approvers": [APPROVER],
                    "notify_services": {},
                    "timeout_seconds": 0.5,
                }
            }
        )
        service = env.approvals.service()
        assert await service.answer(record.id, "accept", AUTOMATION, "api") == (
            "not_approver"
        )
        assert (await task).error_code == "approval_timeout"


async def test_a_move_to_api_only_clears_the_delivery_problem(
    tmp_path: Path,
) -> None:
    """A phone approver with no phone makes a delivery problem. As an
    API-only approver it makes none: the empty event clears the HA repair
    issue (TASK-138)."""
    settings = SettingsComponent()
    async with approval_env(tmp_path, settings=settings) as env:
        seen = delivery_events(env.events)
        service = env.approvals.service()
        await settings.service().update(
            {
                "approvals": {
                    "approvers": [APPROVER, AUTOMATION],
                    "notify_services": {},
                    "timeout_seconds": 5.0,
                }
            }
        )
        await wait_until(lambda: bool(service.delivery_problems))
        assert any(AUTOMATION in p for p in service.delivery_problems)
        await settings.service().update(
            {
                "approvals": {
                    "approvers": [APPROVER],
                    "api_approvers": [AUTOMATION],
                    "notify_services": {},
                    "timeout_seconds": 5.0,
                }
            }
        )
        await wait_until(lambda: service.delivery_problems == ())
        await wait_until(lambda: bool(seen) and seen[-1] == [])


async def test_the_app_user_never_counts(tmp_path: Path) -> None:
    async with approval_env(
        tmp_path, phone=False, approvers=[], api_approvers=[APP_USER_ID]
    ) as env:
        service = env.approvals.service()
        assert service.current_approvers() == frozenset()
        result = await env.h.call(await env.agent(), "ha.call_service", CALL)
        assert result.error_code == "approval_unavailable"


async def test_old_settings_rows_have_no_api_only_approvers(tmp_path: Path) -> None:
    settings = SettingsComponent()
    async with approval_env(tmp_path, settings=settings) as env:
        # A row from before TASK-144 has no api_approvers.
        service = settings.service()
        service._values["approvals"] = {
            "approvers": [APPROVER],
            "notify_services": {},
            "timeout_seconds": 30.0,
        }
        approvals = service.approvals()
        assert approvals is not None
        assert approvals.api_approvers == ()
        env.approvals._on_settings(frozenset({"approvals"}))
        assert env.approvals.service().api_approvers() == frozenset()


@pytest.mark.parametrize(
    "value",
    [
        {"api_approvers": ["not-an-id"]},
        {"api_approvers": [AUTOMATION, AUTOMATION]},
        {"approvers": [AUTOMATION], "api_approvers": [AUTOMATION]},
        {
            "approvers": [APPROVER],
            "api_approvers": [AUTOMATION],
            "notify_services": {AUTOMATION: ["notify.mobile_app_x"]},
        },
    ],
)
def test_settings_refuse_bad_api_only_approvers(value: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ApprovalSettings.model_validate(value)
    config = Config(
        ha_url="", ha_token="", data_dir=Path(), options={"approvals": value}
    )
    if value.get("api_approvers") == [AUTOMATION, AUTOMATION]:
        # The option section drops a repeat, as it does for approvers.
        assert config.section("approvals", ApprovalsConfig).api_approvers == [
            AUTOMATION
        ]
        return
    with pytest.raises(ConfigError):
        config.section("approvals", ApprovalsConfig)


def test_settings_take_api_only_approvers() -> None:
    value = ApprovalSettings.model_validate(
        {"approvers": [APPROVER], "api_approvers": [AUTOMATION]}
    )
    assert value.api_approvers == [AUTOMATION]
    assert ApprovalSettings.model_validate({}).api_approvers == []


async def test_a_phone_approver_without_a_phone_and_an_api_approver_wait(
    tmp_path: Path,
) -> None:
    # The phone approver has no phone: the send reaches no target. The call
    # still waits, because an API-only approver can answer it.
    async with approval_env(
        tmp_path, phone=False, approvers=[APPROVER], api_approvers=[AUTOMATION]
    ) as env:
        service = env.approvals.service()
        task = env.start_call(await env.agent())
        request_id = await waiting(env)
        assert (await env.record(request_id)).status == "pending"
        assert any(APPROVER in problem for problem in service.delivery_problems)
        assert await service.answer(request_id, "accept", AUTOMATION, "api") == (
            "applied"
        )
        assert (await task).ok
        assert len(light_calls(env.ha)) == 1


async def test_a_phone_approver_without_a_phone_alone_fails_closed(
    tmp_path: Path,
) -> None:
    # The same setup with no API-only approver still fails at once.
    async with approval_env(tmp_path, phone=False, approvers=[APPROVER]) as env:
        result = await env.h.call(await env.agent(), "ha.call_service", CALL)
        assert result.error_code == "approval_unavailable"
        assert light_calls(env.ha) == []
