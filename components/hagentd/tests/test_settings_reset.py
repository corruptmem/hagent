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

import pytest
from test_settings import APPROVER, NEW_KEY, Env, _start, _stop

BUDGETS = {"machine.daily_budget_usd": 3.0, "machine.agent_daily_budget_usd": 0.2}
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
        "POST", "/api/settings/reset", {"settings": ["machine.agent_daily_budget_usd"]}
    )
    assert status == 200, body
    assert body["settings"]["machine.agent_daily_budget_usd"] is None
    assert body["settings"]["machine.daily_budget_usd"] == 3.0
    assert body["keys"]["openai"]["source"] == "settings"
    assert env.events[-1].topic == "settings"


async def test_reset_many_settings(env: Env) -> None:
    await _seed(env)
    status, body = await env.request(
        "POST",
        "/api/settings/reset",
        {"settings": ["machine.daily_budget_usd", "machine.agent_daily_budget_usd"]},
    )
    assert status == 200, body
    assert body["settings"]["machine.daily_budget_usd"] is None
    assert body["settings"]["machine.agent_daily_budget_usd"] is None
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
    assert body["settings"]["machine.daily_budget_usd"] == 3.0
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


async def test_restore_names_the_change_that_the_person_saw(env: Env) -> None:
    await _seed(env)
    _, history = await env.request("GET", "/api/settings/history?limit=1")
    seen = history["entries"][0]["id"]
    first = seen - 1
    await env.request("PATCH", "/api/settings", {"machine.daily_budget_usd": 9.0})
    path = f"/api/settings/history/{first}/restore"

    status, body = await env.request("POST", path, {"to": "before", "base_id": seen})

    assert (status, body["error"]["code"]) == (409, "settings_conflict")
    assert body["error"]["details"] == {"current_id": seen + 1}
    assert env.settings.service().stored("machine.daily_budget_usd") == 9.0

    status, body = await env.request(
        "POST", path, {"to": "before", "base_id": seen + 1}
    )
    assert status == 200, body
    assert body["settings"]["machine.daily_budget_usd"] is None
    for wrong in ("7", True, 1.5, None):
        status, body = await env.request("POST", path, {"base_id": wrong})
        assert (status, body["error"]["code"]) == (400, "invalid_body"), wrong


async def test_history_pages(env: Env) -> None:
    await _seed(env)
    _, first = await env.request("GET", "/api/settings/history?limit=1")
    entry_id = first["entries"][0]["id"]
    _, rest = await env.request("GET", f"/api/settings/history?before={entry_id}")
    assert [e["id"] for e in rest["entries"]] == [entry_id - 1]
    status, body = await env.request("GET", "/api/settings/history?limit=x")
    assert (status, body["error"]["code"]) == (400, "invalid_query")


async def test_concurrent_changes_keep_each_other(env: Env) -> None:
    service = env.settings.service()
    await asyncio.gather(
        service.update({"machine.daily_budget_usd": 1.0}),
        service.update({"machine.agent_daily_budget_usd": 2.0}),
        service.reset(["pin_notify"]),
    )
    stored = service.stored_values()
    assert stored["machine.daily_budget_usd"] == 1.0
    assert stored["machine.agent_daily_budget_usd"] == 2.0
    newest = (await service.history(limit=1))[0]
    assert newest.after["machine.daily_budget_usd"] == 1.0
    assert newest.after["machine.agent_daily_budget_usd"] == 2.0
