"""The measured use of each model (TASK-222, ``providers/usage.py``).

The tests write meter rows directly, then read the figures through
``read_usage``, ``ModelUsage``, the catalogue route and the model menu of
``delegate_task``.
"""

from __future__ import annotations

import copy
import json
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request
from hagent_app.agents.definition import AgentDefinition, ModelRef
from hagent_app.code import capabilities as caps
from hagent_app.http.errors import ApiError
from hagent_app.providers.api import CatalogueApi
from hagent_app.providers.usage import (
    MIN_SAMPLES,
    MODEL_CHOICE_LINE,
    PAIRS_SQL,
    ROWS_SQL,
    TOP_PURPOSES,
    ModelUsage,
    read_usage,
)
from hagent_app.storage import Database
from helpers.code import CODE_DEFINITION
from helpers.providers_env import ProvidersEnv
from pydantic_ai.models.test import TestModel

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
LUNA = ("openai", "gpt-6-luna")
INDEX = "provider_calls_model_usage"


def _row(  # noqa: PLR0913 - one meter row, described by its parts
    *,
    provider: str = LUNA[0],
    model: str = LUNA[1],
    purpose: str | None = "code_sub_agent",
    started: datetime = NOW - timedelta(hours=1),
    status: str = "ok",
    error: str | None = None,
    source: str = "provider",
    cost_usd: float = 0.0003,
    output: int = 100,
    stream: dict[str, float] | None = None,
    agent_id: str = "a" * 32,
) -> tuple[Any, ...]:
    return (
        started.isoformat(),
        started.isoformat(),
        started.date().isoformat(),
        agent_id,
        provider,
        "chat",
        model,
        status,
        error,
        output,
        round(cost_usd * 10**12),
        source,
        purpose,
        None if stream is None else json.dumps(stream),
    )


INSERT = (
    "INSERT INTO provider_calls (started_at, finished_at, budget_day, agent_id,"
    " provider, call_type, model, status, error, output_tokens, cost_pusd,"
    " cost_source, purpose, stream_stats) VALUES"
    " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


async def _insert(db: Database, rows: list[tuple[Any, ...]]) -> None:
    def run(conn: sqlite3.Connection) -> None:
        conn.executemany(INSERT, rows)
        conn.commit()

    await db.run(run)


def _streamed(i: int) -> dict[str, float]:
    # TTFT 0.1 s .. 2.0 s; 100 output tokens over 1 s after the first event.
    first = (i + 1) / 10
    return {"first_event_s": first, "last_event_s": first + 1.0}


async def _usage(db: Database, days: int = 7) -> Any:
    since = (NOW - timedelta(days=days)).isoformat()
    return await db.run(lambda conn: read_usage(conn, since, days))


async def test_figures_of_one_purpose(providers_env: StartEnv) -> None:
    """Calls, error classes, TTFT, decode rate and cost per call; the
    estimated costs stay apart; no agent ID in the block."""
    env = await providers_env()
    rows = [_row(stream=_streamed(i), cost_usd=0.001 * (i + 1)) for i in range(20)]
    rows += [
        _row(status="error", error="ModelRateLimitError: 429", source="refused"),
        _row(status="error", error="TimeoutError: the request timed out"),
        _row(status="error", error="ModelHTTPError: 500", cost_usd=0.0),
        _row(source="estimated", cost_usd=5.0),
        # Fewer than 50 output tokens: no decode sample.
        _row(output=10, stream={"first_event_s": 0.5, "last_event_s": 0.6}),
    ]
    await _insert(env.db, rows)
    block = (await _usage(env.db)).block(*LUNA)
    assert block is not None
    assert block["window_days"] == 7
    [fig] = block["by_purpose"]
    assert fig["purpose"] == "code_sub_agent"
    assert fig["calls"] == 25
    assert fig["error_rate"] == round(3 / 25, 4)
    assert fig["errors"] == {"refusal": 1, "timeout": 1, "other": 1}
    # 21 TTFT samples: 0.1 .. 2.0 and 0.5.
    assert fig["ttft_p50_s"] == 1.0
    assert fig["ttft_p90_s"] == 1.8
    assert fig["decode_tps_p50"] == 100.0
    assert fig["estimated_calls"] == 1
    # The estimated USD 5 does not count; 20 calls of 0.001 .. 0.020 and
    # four of USD 0.0003 or 0.
    costs = sorted([0.001 * (i + 1) for i in range(20)] + [0.0003, 0.0003, 0.0, 0.0003])
    assert fig["usd_per_call_mean"] == round(sum(costs) / len(costs), 6)
    assert fig["first"] == fig["last"] == "2026-12-09"
    assert "agent_id" not in json.dumps(block)
    assert "a" * 32 not in json.dumps(block)


async def test_a_metric_is_null_below_the_minimum(providers_env: StartEnv) -> None:
    """Each metric is null below MIN_SAMPLES calls; the count stays."""
    env = await providers_env()
    await _insert(env.db, [_row(stream=_streamed(i)) for i in range(MIN_SAMPLES - 1)])
    # Enough calls, but no streamed call: TTFT and decode stay null.
    await _insert(env.db, [_row(purpose="code_judge") for _ in range(MIN_SAMPLES)])
    usage = await _usage(env.db)
    few = usage.purpose(*LUNA, "code_sub_agent")
    assert few["calls"] == MIN_SAMPLES - 1
    for key in (
        "error_rate",
        "errors",
        "ttft_p50_s",
        "ttft_p90_s",
        "decode_tps_p50",
        "usd_per_call_mean",
        "usd_per_call_p90",
    ):
        assert few[key] is None, key
    judge = usage.purpose(*LUNA, "code_judge")
    assert judge["usd_per_call_mean"] == 0.0003
    assert judge["error_rate"] == 0.0
    assert judge["ttft_p50_s"] is None
    assert judge["decode_tps_p50"] is None


async def test_window_purpose_filter_and_top_purposes(providers_env: StartEnv) -> None:
    env = await providers_env()
    old = NOW - timedelta(days=10)
    rows = [_row(started=old)]
    # Seven purposes: the block keeps the five with the most calls.
    for n in range(7):
        rows += [_row(purpose=f"p{n}") for _ in range(n + 1)]
    await _insert(env.db, rows)
    week = await _usage(env.db, 7)
    month = await _usage(env.db, 30)
    assert week.purpose(*LUNA, "code_sub_agent") is None
    assert month.purpose(*LUNA, "code_sub_agent")["calls"] == 1
    block = week.block(*LUNA)
    assert [p["purpose"] for p in block["by_purpose"]] == [
        "p6",
        "p5",
        "p4",
        "p3",
        "p2",
    ]
    assert len(block["by_purpose"]) == TOP_PURPOSES
    assert [p["purpose"] for p in week.block(*LUNA, "p0")["by_purpose"]] == ["p0"]
    assert week.block(*LUNA, "nothing") is None
    assert week.block("openai", "gpt-other") is None


async def test_the_query_uses_the_index(providers_env: StartEnv) -> None:
    """AC #2: both reads search the index (model, purpose, started_at)."""
    env = await providers_env()

    def plans(conn: sqlite3.Connection) -> list[str]:
        out = []
        for sql, args in (
            (PAIRS_SQL, ()),
            (ROWS_SQL, ("m", "p", NOW.isoformat())),
        ):
            rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", args).fetchall()
            out.append(" ".join(str(r[-1]) for r in rows))
        return out

    pairs, rows = await env.db.run(plans)
    assert INDEX in pairs
    assert f"SEARCH provider_calls USING INDEX {INDEX}" in rows
    assert "started_at>?" in rows


async def test_the_figures_are_cached_for_ten_minutes(
    providers_env: StartEnv,
) -> None:
    """AC #2: a second read within 10 minutes reads no row; a later read
    does. The daily figures stay for the day."""
    env = await providers_env()
    clock = [NOW]
    usage = ModelUsage(env.db, lambda: clock[0])
    await _insert(env.db, [_row()])
    first = await usage.snapshot("7d")
    assert first is not None
    assert await usage.daily("7d") is first
    await _insert(env.db, [_row()])
    clock[0] = NOW + timedelta(minutes=9)
    assert await usage.snapshot("7d") is first
    clock[0] = NOW + timedelta(minutes=11)
    later = await usage.snapshot("7d")
    assert later is not first
    assert later is not None
    fig = later.purpose(*LUNA, "code_sub_agent")
    assert fig is not None
    assert fig["calls"] == 2
    # The daily figures change only on the next day (prompt cache).
    assert await usage.daily("7d") is first
    clock[0] = NOW + timedelta(days=1)
    assert (await usage.daily("7d")) is not first
    assert await usage.snapshot("none") is None


async def _get(api: CatalogueApi, query: str) -> dict[str, Any]:
    response = await api.index(
        make_mocked_request("GET", f"/api/models/catalogue{query}")
    )
    data: dict[str, Any] = json.loads(response.text or "{}")
    return data


async def test_catalogue_route_has_the_usage_block(providers_env: StartEnv) -> None:
    """AC #1: GET api/models/catalogue gives the usage block per model and
    purpose; usage=none leaves it out."""
    env = await providers_env(lambda: NOW)
    await _insert(env.db, [_row() for _ in range(MIN_SAMPLES)])
    await _insert(env.db, [_row(purpose="code_judge")])
    api = CatalogueApi(env.component)
    data = await _get(api, "?provider=openai&q=gpt-6")
    luna = next(m for m in data["models"] if m["model"] == "gpt-6-luna")
    purposes = {p["purpose"]: p for p in luna["usage"]["by_purpose"]}
    assert set(purposes) == {"code_sub_agent", "code_judge"}
    assert purposes["code_sub_agent"]["usd_per_call_mean"] == 0.0003
    assert purposes["code_judge"]["usd_per_call_mean"] is None
    other = next(m for m in data["models"] if m["model"] != "gpt-6-luna")
    assert other["usage"] is None
    one = await _get(api, "?provider=openai&q=gpt-6-luna&purpose=code_judge")
    luna = next(m for m in one["models"] if m["model"] == "gpt-6-luna")
    assert [p["purpose"] for p in luna["usage"]["by_purpose"]] == ["code_judge"]
    none = await _get(api, "?provider=openai&q=gpt-6-luna&usage=none")
    assert all("usage" not in m for m in none["models"])
    for bad in ("?usage=1d", "?purpose=Bad-Purpose"):
        with pytest.raises(ApiError) as err:
            await _get(api, bad)
        assert err.value.code == "invalid_query"


def test_menu_note_has_the_sub_agent_cost() -> None:
    """AC #3: the note of a model with a measured sub-agent cost ends with
    the cost per call, the window and the call count; a model with no
    cost keeps its plain note."""
    luna = ModelRef(provider="openai", model="gpt-6-luna")
    data = copy.deepcopy(CODE_DEFINITION)
    data["models"] = {
        **data["models"],
        "chat": {"provider": "openai", "model": "gpt-6.1-terra"},
    }
    definition = AgentDefinition.model_validate_json(json.dumps(data))
    figures = {
        LUNA: {"purpose": "code_sub_agent", "calls": 1882, "usd_per_call_mean": 0.0003},
        ("openai", "gpt-6.1-terra"): {
            "purpose": "code_sub_agent",
            "calls": 3,
            "usd_per_call_mean": None,
        },
    }

    def facts(provider: str, model: str) -> str | None:
        return caps.menu_fact(None, figures.get((provider, model)), 7)

    menu = caps.model_menu(
        definition, lambda _ref: TestModel(), default=luna, facts=facts
    )
    assert menu["openai/gpt-6-luna"].description == (
        f"{caps.MENU_NOTE_DEFAULT} (~USD 0.0003 per sub-agent call, 7 d, 1,882 calls)"
    )
    assert menu["openai/gpt-6.1-terra"].description == caps.MENU_NOTE_CHAT
    assert caps.menu_fact(None, None, 7) is None
    # TASK-223: the operator tier comes first; a tier alone is a fact.
    assert caps.menu_fact("light", figures[LUNA], 7) == (
        "light — ~USD 0.0003 per sub-agent call, 7 d, 1,882 calls"
    )
    assert caps.menu_fact("heavy", None, 7) == "heavy"
    assert MODEL_CHOICE_LINE in caps.SUB_AGENT_GUIDANCE
