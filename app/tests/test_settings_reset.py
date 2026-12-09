"""Reset installation settings to their defaults, and the settings history.

Task-32: the API returns the default of each setting, resets one, many or
all settings, deletes API keys only on request, and records each change in
a history that a person can restore. No history entry holds an API key.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import make_mocked_request
from hagent_app.settings.api import request_actor
from test_settings import APPROVER, NEW_KEY, Env, _start, _stop

BUDGETS = {"pipeline.daily_budget_usd": 3.0, "pipeline.agent_daily_budget_usd": 0.2}
PIN_NOTIFY = {"users": [APPROVER], "services": []}


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    started, db = await _start(tmp_path / "a", {}, {})
    try:
        yield started
    finally:
        await _stop(started, db)


async def _seed(env: Env) -> dict[str, Any]:
    status, body = await env.request(
        "PATCH",
        "/api/settings",
        {**BUDGETS, "genai_prices_auto_update": True, "pin_notify": PIN_NOTIFY},
    )
    assert status == 200, body
    status, body = await env.request(
        "PUT", "/api/settings/keys/openai", {"key": NEW_KEY}
    )
    assert status == 200, body
    return body  # type: ignore[no-any-return]


async def test_defaults_hold_every_setting(tmp_path: Path) -> None:
    started, db = await _start(tmp_path / "b", {}, {})
    try:
        _, body = await started.request("GET", "/api/settings")
    finally:
        await _stop(started, db)
    assert set(body["defaults"]) == set(body["settings"])
    # TASK-159 removed the approval settings and the guard judge model.
    assert not {"approvals", "guard_judge_model"} & set(body["defaults"])


async def test_reset_one_setting(env: Env) -> None:
    await _seed(env)
    status, body = await env.request(
        "POST", "/api/settings/reset", {"settings": ["pipeline.agent_daily_budget_usd"]}
    )
    assert status == 200, body
    assert body["settings"]["pipeline.agent_daily_budget_usd"] is None
    assert body["settings"]["pipeline.daily_budget_usd"] == 3.0
    assert body["keys"]["openai"]["source"] == "settings"
    assert env.events[-1].topic == "settings"


async def test_reset_many_settings(env: Env) -> None:
    await _seed(env)
    status, body = await env.request(
        "POST",
        "/api/settings/reset",
        {"settings": ["pipeline.daily_budget_usd", "pipeline.agent_daily_budget_usd"]},
    )
    assert status == 200, body
    assert body["settings"]["pipeline.daily_budget_usd"] is None
    assert body["settings"]["pipeline.agent_daily_budget_usd"] is None
    assert body["settings"]["pin_notify"] == PIN_NOTIFY


async def test_reset_all_keeps_api_keys_by_default(env: Env) -> None:
    await _seed(env)
    status, body = await env.request("POST", "/api/settings/reset", {})
    assert status == 200, body
    assert all(v is None for v in body["settings"].values())
    assert body["keys"]["openai"]["source"] == "settings"
    assert env.settings.service().key("openai") is not None


async def test_reset_all_with_api_keys_deletes_only_settings_keys(env: Env) -> None:
    await _seed(env)
    status, preview = await env.request(
        "POST", "/api/settings/reset", {"api_keys": True, "preview": True}
    )
    assert status == 200, preview
    assert preview["api_keys"] == ["openai"]
    names = {c["name"] for c in preview["changes"]}
    assert names == {*BUDGETS, "genai_prices_auto_update", "pin_notify"}
    # A preview changes nothing.
    assert env.settings.service().key("openai") is not None

    status, body = await env.request("POST", "/api/settings/reset", {"api_keys": True})
    assert status == 200, body
    assert env.settings.service().key("openai") is None
    # The option key of the test environment is in use again.
    assert body["keys"]["openai"]["source"] == "options"
    assert NEW_KEY not in json.dumps(body)


async def test_reset_rejects_unknown_names(env: Env) -> None:
    status, body = await env.request(
        "POST", "/api/settings/reset", {"settings": ["nope"]}
    )
    assert (status, body["error"]["code"]) == (400, "invalid_body")
    status, body = await env.request("POST", "/api/settings/reset", {"keys": True})
    assert (status, body["error"]["code"]) == (400, "invalid_body")
    status, body = await env.request("POST", "/api/settings/reset", {"api_keys": "yes"})
    assert (status, body["error"]["code"]) == (400, "invalid_body")


async def test_history_records_each_change_without_key_values(env: Env) -> None:
    await _seed(env)
    await env.request("POST", "/api/settings/reset", {"api_keys": True})
    status, body = await env.request("GET", "/api/settings/history")
    assert status == 200, body
    entries = body["entries"]
    assert [e["action"] for e in entries] == ["reset", "key_set", "change"]
    reset, key_set, change = entries
    assert change["actor"] == {"kind": "person", "id": None}
    assert change["before"]["pin_notify"] is None
    assert change["after"]["pin_notify"] == PIN_NOTIFY
    assert key_set["names"] == ["api_key.openai"]
    assert key_set["keys_before"] == {
        "openai": False,
        "openrouter": False,
        "anthropic": False,
    }
    assert key_set["keys_after"] == {
        "openai": True,
        "openrouter": False,
        "anthropic": False,
    }
    assert reset["keys_after"]["openai"] is False
    assert all(v is None for v in reset["after"].values())
    assert NEW_KEY not in json.dumps(body)
    rows = await env.settings.service()._db.run(
        lambda c: c.execute("SELECT * FROM app_settings_history").fetchall()
    )
    assert NEW_KEY not in json.dumps([list(r) for r in rows])


async def test_restore_undoes_a_reset_but_never_a_key(env: Env) -> None:
    await _seed(env)
    await env.request("POST", "/api/settings/reset", {"api_keys": True})
    _, history = await env.request("GET", "/api/settings/history?limit=1")
    reset_id = history["entries"][0]["id"]

    status, body = await env.request(
        "POST", f"/api/settings/history/{reset_id}/restore", {"to": "before"}
    )
    assert status == 200, body
    assert body["settings"]["pipeline.daily_budget_usd"] == 3.0
    assert body["settings"]["pin_notify"] == PIN_NOTIFY
    assert body["settings"]["genai_prices_auto_update"] is True
    # The key stays deleted: a restore never changes keys.
    assert env.settings.service().key("openai") is None

    _, history = await env.request("GET", "/api/settings/history?limit=1")
    restore = history["entries"][0]
    assert restore["action"] == "restore"
    assert restore["restored_from"] == reset_id


async def test_restore_errors(env: Env) -> None:
    status, body = await env.request(
        "POST", "/api/settings/history/999/restore", {"to": "before"}
    )
    assert (status, body["error"]["code"]) == (404, "history_not_found")
    await _seed(env)
    status, body = await env.request(
        "POST", "/api/settings/history/1/restore", {"to": "sideways"}
    )
    assert (status, body["error"]["code"]) == (400, "invalid_body")


async def test_history_pages(env: Env) -> None:
    await _seed(env)
    _, first = await env.request("GET", "/api/settings/history?limit=1")
    entry_id = first["entries"][0]["id"]
    _, rest = await env.request("GET", f"/api/settings/history?before={entry_id}")
    assert [e["id"] for e in rest["entries"]] == [entry_id - 1]
    status, body = await env.request("GET", "/api/settings/history?limit=x")
    assert (status, body["error"]["code"]) == (400, "invalid_query")


def test_request_actor_trusts_the_user_header_only_from_the_supervisor() -> None:
    def request(peer: str, user: str) -> Any:
        transport = Mock()
        transport.get_extra_info.return_value = (peer, 1234)
        return make_mocked_request(
            "PATCH",
            "/api/settings",
            headers={"X-Remote-User-Id": user},
            transport=transport,
        )

    assert request_actor(request("172.30.32.2", APPROVER)).id == APPROVER
    assert request_actor(request("127.0.0.1", APPROVER)).id is None
    assert request_actor(request("172.30.32.2", "not-an-id")).id is None


async def test_concurrent_changes_keep_each_other(env: Env) -> None:
    service = env.settings.service()
    await asyncio.gather(
        service.update({"pipeline.daily_budget_usd": 1.0}),
        service.update({"pipeline.agent_daily_budget_usd": 2.0}),
        service.reset(["pin_notify"]),
    )
    stored = service.stored_values()
    assert stored["pipeline.daily_budget_usd"] == 1.0
    assert stored["pipeline.agent_daily_budget_usd"] == 2.0
    newest = (await service.history(limit=1))[0]
    assert newest.after["pipeline.daily_budget_usd"] == 1.0
    assert newest.after["pipeline.agent_daily_budget_usd"] == 2.0
