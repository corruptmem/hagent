"""Settings for each harness (TASK-208.4).

Only the provider settings and the UX settings are general. Each other
setting is a harness setting with the scoped name ``<kind>.<name>``. Each
harness reads only its own. The upgrade copies each old value into each
harness that read it, an old history entry restores the same way, an agent
cannot change a backstop of any harness, and the budget of one harness
never stops an agent of another harness.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.ha import HAClient, StateCache
from hagent_app.harness.descriptor import (
    BUDGET_SETTINGS,
    DESCRIPTORS,
    HARNESS_SETTINGS,
    HarnessDescriptor,
)
from hagent_app.providers import BudgetExceededError, CallSpec, ProvidersComponent
from hagent_app.providers.allowed_models import DEFAULT_ALLOWED_MODELS
from hagent_app.providers.meter import harness_payer
from hagent_app.providers.prices import TokenUsage
from hagent_app.settings import SettingsComponent
from hagent_app.settings.api import setting_scopes
from hagent_app.settings.model import (
    GENERAL_SETTINGS,
    Actor,
    HarnessPatch,
    SettingsPatchError,
    parse_patch,
    setting_names,
)
from hagent_app.settings.service import SettingsPersonOnlyError
from hagent_app.storage import Database, connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition
from helpers.fake_providers import FakeProviders, provider_options

MIGRATION = "20261209032602_harness_settings.sql"
REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261209032602_harness_settings.sql"
)
MILLION_INPUT = TokenUsage(input_tokens=1_000_000)

# A stored value for each setting before TASK-208.4. Each one differs
# from its default.
OLD_VALUES: dict[str, Any] = {
    "installation_daily_budget_usd": 7.5,
    "agent_daily_budget_usd": 0.75,
    "low_credit_threshold_usd": 3.0,
    "decision_models": [{"provider": "openai", "model": "gpt-6-decide"}],
    "default_cache_lifetime": "1h",
    "review_prompt": "Review the day.",
    "summary_instructions": "Keep it short.",
    "workspace_quota_mb": 250,
    "workspace_max_entries": 2000,
    "tool_result_threshold_chars": 9000,
    "tool_result_retention_days": 3,
    "sandbox_limits": {"cpu_seconds": 40},
    "sandbox_min_free_disk_mb": 2048,
    "rule_backtest_cases": 20,
    "rule_backtest_seconds": 60,
    "code_agents": True,
    "max_workers": 6,
    "repo_git_warning_mb": 900,
    "refusal_fallback_model": "off",
    "job_models": {"advisor": "chat"},
    "allowed_models": ["openai/*"],
    "library_skills_default": [],
    "pin_notify": {"users": [], "services": ["mobile_app_phone"]},
    "code_retention": {"turn_days": 100},
}
# The old names that the migration copied into the harnesses or removed.
OLD_SCOPED = OLD_VALUES.keys() - {"low_credit_threshold_usd", "pin_notify"}
# An API key row (``settings/service.py``): no migration touches it.
API_KEY_ROW = ("api_key.openai", json.dumps("sk-test-208"))


@asynccontextmanager
async def _started(data_dir: Path, **options: Any) -> AsyncIterator[SettingsComponent]:
    """A started settings component and providers component on the
    database in ``data_dir``."""
    await asyncio.to_thread(data_dir.mkdir, parents=True, exist_ok=True)
    db = await Database.open(data_dir / "hagent.db")
    config = Config(
        ha_url="ws://unused.invalid/api/websocket",
        ha_token="unused",  # noqa: S106 - not a secret
        data_dir=data_dir,
        options={"providers": provider_options(**options)},
    )
    ha = HAClient(config.ha_url, config.ha_token)  # never started
    ctx = AppContext(config, db, ha, StateCache(ha), "test-installation")
    settings = SettingsComponent()
    providers = ProvidersComponent(
        http_client=FakeProviders().client(), settings=settings
    )
    await settings.start(ctx)
    await providers.start(ctx)
    settings.providers = providers  # type: ignore[attr-defined]
    try:
        yield settings
    finally:
        await providers.stop()
        await settings.stop()
        await db.close()


# ------------------------------------------------------------------ scopes


def test_each_built_in_harness_has_the_budgets_and_known_settings() -> None:
    for descriptor in DESCRIPTORS:
        names = descriptor.setting_names()
        assert names[: len(BUDGET_SETTINGS)] == BUDGET_SETTINGS
        assert set(names) <= HARNESS_SETTINGS | set(BUDGET_SETTINGS)
    # Each harness setting has a field in the patch model, and no general
    # setting is a harness setting.
    assert set(HarnessPatch.model_fields) == HARNESS_SETTINGS | set(BUDGET_SETTINGS)
    assert not set(GENERAL_SETTINGS) & set(HarnessPatch.model_fields)


def test_only_provider_and_ux_settings_are_general() -> None:
    assert set(GENERAL_SETTINGS) == {
        "low_credit_threshold_usd",
        "spend_difference_usd",
        "price_overrides",
        "genai_prices_auto_update",
        "openrouter_anthropic_first_party",
        "anthropic_max_output_tokens",
        "compaction_max_output_tokens",
        "cache_lifetime_overrides",
        "pin_notify",
        # TASK-219: the database size warning applies to the installation.
        "database_warning_mb",
        # TASK-231.1: the stall threshold of the app.
        "stall_threshold_ms",
        # TASK-223: the operator label of a model applies to all agents.
        "model_labels",
    }
    scopes = setting_scopes()
    assert [s["scope"] for s in scopes] == ["general", *DESCRIPTORS.kinds()]
    listed = [n for s in scopes for n in s["settings"]]
    assert listed == list(setting_names())
    assert len(set(listed)) == len(listed)


def test_a_descriptor_cannot_name_an_unknown_or_budget_setting() -> None:
    with pytest.raises(ValueError, match="harness setting"):
        HarnessDescriptor(kind="x", title="X", settings=("no_such_setting",))
    with pytest.raises(ValueError, match="harness setting"):
        HarnessDescriptor(kind="x", title="X", settings=("daily_budget_usd",))
    with pytest.raises(ValueError, match="harness setting"):
        HarnessDescriptor(
            kind="x", title="X", settings=("trace_limits", "trace_limits")
        )


def test_a_patch_takes_scoped_names_of_the_harness_only() -> None:
    patch = parse_patch(
        {
            "machine.allowed_models": ["openai/*"],
            "low_credit_threshold_usd": 2,
            "machine.daily_budget_usd": None,
        }
    )
    assert patch.changes() == {
        "machine.allowed_models": ["openai/*"],
        "low_credit_threshold_usd": 2.0,
        "machine.daily_budget_usd": None,
    }
    with _other_harness(), pytest.raises(SettingsPatchError) as info:
        parse_patch(
            {
                # This harness has no trace limits.
                f"{OTHER}.trace_limits": {},
                # No harness has this kind. TASK-255.4 removed "code".
                "robot.daily_budget_usd": 1,
                "code.daily_budget_usd": 1,
                # A harness setting needs its kind.
                "allowed_models": [],
                "machine.trace_limits": {"no_such_limit": 1},
            }
        )
    locs = [d["loc"] for d in info.value.details]
    assert [f"{OTHER}.trace_limits"] in locs
    assert ["robot.daily_budget_usd"] in locs
    assert ["code.daily_budget_usd"] in locs
    assert ["allowed_models"] in locs
    assert any(loc[0] == "machine.trace_limits" for loc in locs)


# The kind of a second harness. The app has one built-in harness, but the
# settings and the budgets of two harnesses must stay apart.
OTHER = "other208"


@contextmanager
def _other_harness() -> Iterator[HarnessDescriptor]:
    other = HarnessDescriptor(kind=OTHER, title="Other", settings=("allowed_models",))
    DESCRIPTORS.register(other)
    try:
        yield other
    finally:
        DESCRIPTORS.unregister(other.kind)


async def test_each_harness_reads_only_its_own_settings(tmp_path: Path) -> None:
    async with _started(tmp_path) as settings:
        await settings.service().update(
            {
                "machine.allowed_models": ["openai/*"],
                "machine.daily_budget_usd": 2.0,
            }
        )
        with _other_harness():
            machine, other = settings.harness("machine"), settings.harness(OTHER)
            assert machine.allowed_models() == ("openai/*",)
            assert other.allowed_models() == DEFAULT_ALLOWED_MODELS
            assert machine.daily_budget_usd() == 2.0
            assert other.daily_budget_usd() == 5.0  # the option default
            assert f"{OTHER}.daily_budget_usd" in setting_names()
            assert f"{OTHER}.allowed_models" in setting_names()


async def test_an_agent_cannot_change_a_backstop_of_any_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        service = settings.service()
        agent = Actor("agent", "a" * 32)
        for name, value in (
            ("machine.daily_budget_usd", 100.0),
            ("machine.allowed_models", ["openai/*"]),
            ("machine.library_skills_default", []),
            ("machine.record_retention", {"chat_days": 100}),
        ):
            with pytest.raises(SettingsPersonOnlyError, match=name):
                await service.update({name: value}, agent)
            assert service.stored(name) is None
        person = Actor("person", "b" * 32)
        await service.update({"machine.daily_budget_usd": 1.0}, person)
        assert service.stored("machine.daily_budget_usd") == 1.0


# --------------------------------------------------------------- migration


def _old_database(path: Path) -> tuple[sqlite3.Connection, str, str]:
    """A database in the state before the migration: one code agent, one
    pipeline agent and every old setting row. The app no longer writes such
    agents, so plain SQL writes them."""
    conn = connect(path)
    migrate(conn, default_source())
    ids = {kind: uuid.uuid4().hex for kind in ("code", "pipeline")}
    for kind, agent_id in ids.items():
        conn.execute(
            "INSERT INTO agents (id, name, enabled, current_version, created_at,"
            " updated_at) VALUES (?, ?, 1, 1, 't', 't')",
            (agent_id, kind),
        )
        conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change,"
            " created_at) VALUES (?, 1, ?, 'create', 't')",
            (agent_id, json.dumps({**definition(name=kind), "kind": kind})),
        )
    # Back to the old schema: the revert file drops agents.kind.
    conn.executescript(REVERT.read_text())
    conn.execute("DELETE FROM app_settings")
    for name, value in OLD_VALUES.items():
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, 't')",
            (name, json.dumps(value)),
        )
    return conn, ids["code"], ids["pipeline"]


def test_the_migration_copies_each_value_into_each_harness(tmp_path: Path) -> None:
    conn, code_id, pipeline_id = _old_database(tmp_path / "db.sqlite")
    conn.executescript((default_source() / MIGRATION).read_text())
    rows = {
        k: json.loads(v)
        for k, v in conn.execute("SELECT key, value FROM app_settings").fetchall()
    }
    # A setting that both harnesses read went to both, and a setting of one
    # harness to that harness.
    for scope in ("code", "pipeline"):
        assert rows[f"{scope}.daily_budget_usd"] == 7.5
        assert rows[f"{scope}.allowed_models"] == ["openai/*"]
        assert rows[f"{scope}.workspace_quota_mb"] == 250
    assert rows["code.job_models"] == {"advisor": "chat"}
    assert rows["code.code_retention"] == {"turn_days": 100}
    assert rows["pipeline.review_prompt"] == "Review the day."
    assert not any(name.startswith("machine.") for name in rows)
    # No old name stays, and the removed settings are gone.
    assert not set(rows) & set(OLD_SCOPED)
    assert rows["low_credit_threshold_usd"] == 3.0
    kinds = dict(conn.execute("SELECT id, kind FROM agents").fetchall())
    assert kinds == {code_id: "code", pipeline_id: "pipeline"}
    backup = dict(conn.execute("SELECT key, value FROM harness_settings_backup"))
    assert {k: json.loads(v) for k, v in backup.items()} == {
        k: v for k, v in OLD_VALUES.items() if k in OLD_SCOPED
    }
    conn.close()


def test_a_new_agent_gets_the_kind_of_its_first_version(tmp_path: Path) -> None:
    # The trigger of the migration sets agents.kind, so the insert of an
    # agent does not name the column (older schemas in tests keep working).
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    machine = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(name="Box")))
    )
    conn.commit()
    assert store.agent_kinds(conn) == {machine.id: "machine"}


def _settings_rows(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        k: json.loads(v)
        for k, v in conn.execute("SELECT key, value FROM app_settings").fetchall()
    }


def _add_api_key(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, 't')",
        API_KEY_ROW,
    )


def test_the_revert_file_puts_the_old_rows_back(tmp_path: Path) -> None:
    conn, _code, _pipeline = _old_database(tmp_path / "db.sqlite")
    _add_api_key(conn)
    conn.executescript((default_source() / MIGRATION).read_text())
    assert _settings_rows(conn)["api_key.openai"] == "sk-test-208"
    conn.executescript(REVERT.read_text())
    rows = _settings_rows(conn)
    # The revert keeps the API keys: it deletes only the scoped rows of the
    # harnesses.
    assert rows.pop("api_key.openai") == "sk-test-208"
    assert rows == OLD_VALUES
    columns = [r[1] for r in conn.execute("PRAGMA table_info(agents)")]
    assert "kind" not in columns
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert "harness_settings_backup" not in tables
    conn.close()


def test_a_second_upgrade_backs_up_the_rows_of_its_time(tmp_path: Path) -> None:
    """Upgrade, revert, change a setting on the old release, upgrade and
    revert again: the second revert gives the later value."""
    conn, _code, _pipeline = _old_database(tmp_path / "db.sqlite")
    migration = (default_source() / MIGRATION).read_text()
    conn.executescript(migration)
    conn.executescript(REVERT.read_text())
    conn.execute(
        "UPDATE app_settings SET value = ? WHERE key = 'job_models'",
        (json.dumps({"advisor": "chat", "sub_agent": "chat"}),),
    )
    conn.executescript(migration)
    assert _settings_rows(conn)["code.job_models"] == {
        "advisor": "chat",
        "sub_agent": "chat",
    }
    conn.executescript(REVERT.read_text())
    assert _settings_rows(conn)["job_models"] == {
        "advisor": "chat",
        "sub_agent": "chat",
    }
    conn.close()


async def test_an_old_history_entry_restores_only_the_known_names(
    tmp_path: Path,
) -> None:
    """An entry from before TASK-208.4 holds names of removed settings. The
    entry still reads, and a restore changes only the settings that the app
    knows."""
    async with _started(tmp_path) as settings:
        service = settings.service()
        db = service._db
        before: dict[str, Any] = dict.fromkeys(OLD_VALUES)
        after = {**before, "workspace_quota_mb": 400, "low_credit_threshold_usd": 4.0}
        names = ["workspace_quota_mb", "low_credit_threshold_usd"]

        def write(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO app_settings_history (changed_at, actor_kind, "
                "actor_id, action, names, before, after, keys_before, "
                "keys_after, restored_from) VALUES (?, 'person', NULL, 'change',"
                " ?, ?, ?, '{}', '{}', NULL)",
                (
                    datetime.now(UTC).isoformat(),
                    json.dumps(names),
                    json.dumps(before),
                    json.dumps(after),
                ),
            )
            return int(cur.lastrowid or 0)

        entry_id = await db.run(write)
        entry = await service.history_entry(entry_id)
        assert entry is not None
        assert entry.names == tuple(names)
        changed = await service.restore(
            entry_id, to="after", actor=Actor("person", None)
        )
        assert changed == {"low_credit_threshold_usd"}
        assert service.stored("low_credit_threshold_usd") == 4.0


# ------------------------------------------------------------------ budgets


def _spec(agent_id: str | None) -> CallSpec:
    return CallSpec(agent_id, "openai", "chat", "gpt-4o-mini", "openai")


async def _agents(settings: SettingsComponent) -> tuple[str, str]:
    """A machine agent and an agent of the second harness."""
    service = settings.service()
    db = service._db

    def run(conn: sqlite3.Connection) -> tuple[str, str]:
        made = [
            store.create_agent(
                conn,
                store.parse_definition(json.dumps(definition(kind=kind, name=kind))),
            )
            for kind in ("machine", OTHER)
        ]
        return made[0].id, made[1].id

    return await db.run(run)


@pytest.fixture
def _second_harness() -> Iterator[None]:
    with _other_harness():
        yield


@pytest.mark.usefixtures("_second_harness")
async def test_a_harness_budget_stops_only_the_agents_of_its_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path, agent_daily_budget_usd=10.0) as settings:
        machine_id, other_id = await _agents(settings)
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        meter = providers.meter
        # gpt-4o-mini: USD 0.15 per million input tokens.
        await settings.service().update(
            {"machine.daily_budget_usd": 0.20, f"{OTHER}.daily_budget_usd": 0.20}
        )
        async with meter.call(_spec(machine_id), MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        # The machine harness budget has 0.05 left: the next machine call
        # does not fit.
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(machine_id), MILLION_INPUT):
                pass
        assert (info.value.scope, info.value.payer) == (
            "installation",
            harness_payer("machine"),
        )
        [spent] = await meter.spent_budgets(machine_id)
        assert (spent.scope, spent.harness, spent.agent_id) == (
            "installation",
            "machine",
            None,
        )
        assert spent.to_data()["harness"] == "machine"
        # The other agent is not stopped by the machine budget.
        assert await meter.spent_budgets(other_id) == []
        async with meter.call(_spec(other_id), MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        # It is stopped by its own harness budget.
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(other_id), MILLION_INPUT):
                pass
        assert info.value.payer == harness_payer(OTHER)
        state = await meter.harness_state(other_id)
        assert state.spent_usd == Decimal("0.15")
        assert state.budget_usd == Decimal("0.2")


@pytest.mark.usefixtures("_second_harness")
async def test_calls_of_no_agent_pay_from_the_budget_of_their_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        machine_id, other_id = await _agents(settings)
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        meter = providers.meter
        await settings.service().update({f"{OTHER}.daily_budget_usd": 0.20})
        spec = replace(_spec(None), harness=OTHER)
        async with meter.call(spec, MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(other_id), MILLION_INPUT):
                pass
        assert info.value.payer == harness_payer(OTHER)
        assert (await meter.harness_state(machine_id)).spent_usd == 0


async def test_an_old_history_entry_of_the_removed_budget_names_no_setting(
    tmp_path: Path,
) -> None:
    """A restore of an entry from before TASK-231.6 raises no budget."""
    async with _started(tmp_path) as settings:
        service = settings.service()
        with pytest.raises(ValueError, match="unknown settings"):
            await service.update({"no_agent_daily_budget_usd": 5.0})


@pytest.mark.usefixtures("_second_harness")
async def test_the_default_agent_budget_is_the_one_of_its_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        machine_id, other_id = await _agents(settings)
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        meter = providers.meter
        meter.budget_lookup = None
        await settings.service().update(
            {
                f"{OTHER}.agent_daily_budget_usd": 1.25,
                "machine.agent_daily_budget_usd": 0.3,
            }
        )
        assert await meter.agent_budget_usd(other_id) == Decimal("1.25")
        assert await meter.agent_budget_usd(machine_id) == Decimal("0.3")
