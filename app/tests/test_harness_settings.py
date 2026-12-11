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
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.app import AppContext, default_components
from hagent_app.config import Config
from hagent_app.ha import HAClient, StateCache
from hagent_app.harness.descriptor import (
    BUDGET_SETTINGS,
    DESCRIPTORS,
    HARNESS_SETTINGS,
    HarnessDescriptor,
)
from hagent_app.pipeline.turns import TurnsComponent
from hagent_app.providers import BudgetExceededError, CallSpec, ProvidersComponent
from hagent_app.providers.allowed_models import ModelUnknownError
from hagent_app.providers.meter import harness_payer
from hagent_app.providers.prices import TokenUsage
from hagent_app.settings import SettingsComponent
from hagent_app.settings.api import setting_scopes
from hagent_app.settings.model import (
    GENERAL_SETTINGS,
    LEGACY_SETTINGS,
    Actor,
    HarnessPatch,
    SettingsPatchError,
    legacy_names,
    legacy_values,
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
        "price_overrides",
        "genai_prices_auto_update",
        "openrouter_anthropic_first_party",
        "anthropic_max_output_tokens",
        "compaction_max_output_tokens",
        "cache_lifetime_overrides",
        "pin_notify",
        # TASK-219: the database size warning applies to the installation.
        "database_warning_mb",
        # TASK-189: the host memory guard: the host is one for all harnesses.
        "sandbox_memory_guard",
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
        HarnessDescriptor(kind="x", title="X", settings=("job_models", "job_models"))


def test_a_patch_takes_scoped_names_of_the_harness_only() -> None:
    patch = parse_patch(
        {
            "code.job_models": {"advisor": "chat"},
            "pipeline.review_prompt": "Look again.",
            "low_credit_threshold_usd": 2,
            "code.daily_budget_usd": None,
        }
    )
    assert patch.changes() == {
        "code.job_models": {"advisor": "chat"},
        "pipeline.review_prompt": "Look again.",
        "low_credit_threshold_usd": 2.0,
        "code.daily_budget_usd": None,
    }
    with pytest.raises(SettingsPatchError) as info:
        parse_patch(
            {
                # The code harness has no review prompt.
                "code.review_prompt": "x",
                # No harness has this kind.
                "robot.daily_budget_usd": 1,
                # A harness setting needs its kind.
                "job_models": {},
                "pipeline.workspace_quota_mb": 0,
            }
        )
    locs = [d["loc"] for d in info.value.details]
    assert ["code.review_prompt"] in locs
    assert ["robot.daily_budget_usd"] in locs
    assert ["job_models"] in locs
    assert ["pipeline.workspace_quota_mb"] in locs


@contextmanager
def _fake_harness() -> Iterator[HarnessDescriptor]:
    fake = HarnessDescriptor(
        kind="fake208", title="Fake", settings=("workspace_quota_mb",)
    )
    DESCRIPTORS.register(fake)
    try:
        yield fake
    finally:
        DESCRIPTORS.unregister(fake.kind)


async def test_each_harness_reads_only_its_own_settings(tmp_path: Path) -> None:
    async with _started(tmp_path) as settings:
        service = settings.service()
        await service.update(
            {
                "code.workspace_quota_mb": 300,
                "pipeline.tool_result_threshold_chars": 6000,
                "code.daily_budget_usd": 2.0,
            }
        )
        code, pipeline = settings.harness("code"), settings.harness("pipeline")
        assert code.workspace_quota_mb() == 300
        assert pipeline.workspace_quota_mb() is None
        assert pipeline.tool_result_threshold_chars() == 6000
        # The code harness has no tool result setting: the default applies.
        assert code.tool_result_threshold_chars() is None
        assert code.daily_budget_usd() == 2.0
        assert pipeline.daily_budget_usd() == 5.0  # the option default
        # A harness with no job_models setting uses the chat model.
        with _fake_harness():
            fake = settings.harness("fake208")
            assert fake.job_model("advisor") is None
            assert fake.daily_budget_usd() == 5.0
            assert "fake208.daily_budget_usd" in setting_names()
            assert "fake208.workspace_quota_mb" in setting_names()


async def test_an_agent_cannot_change_a_backstop_of_any_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        service = settings.service()
        agent = Actor("agent", "a" * 32)
        for name, value in (
            ("code.daily_budget_usd", 100.0),
            ("pipeline.daily_budget_usd", 100.0),
            ("code.sandbox_limits", {"cpu_seconds": 600}),
            ("pipeline.allowed_models", ["openai/*"]),
            ("code.library_skills_default", []),
        ):
            with pytest.raises(SettingsPersonOnlyError, match=name):
                await service.update({name: value}, agent)
            assert service.stored(name) is None
        await service.update({"code.workspace_quota_mb": 10}, agent)
        await service.update({"code.daily_budget_usd": 1.0}, Actor("person", "b" * 32))
        assert service.stored("code.daily_budget_usd") == 1.0


# --------------------------------------------------------------- migration


def _old_database(path: Path) -> tuple[sqlite3.Connection, str, str, str]:
    """A database in the state before the migration: one code agent, one
    pipeline agent, one code agent with its own commit reminder and every
    old setting row."""
    conn = connect(path)
    migrate(conn, default_source())
    code = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(kind="code")))
    )
    own = definition(kind="code", name="Own reminder")
    own.setdefault("turns", {})["commit_reminder_hours"] = 12
    reminder = store.create_agent(conn, store.parse_definition(json.dumps(own)))
    pipeline = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(name="Pipe")))
    )
    # Back to the old schema: the revert file drops agents.kind.
    conn.executescript(REVERT.read_text())
    conn.execute("DELETE FROM app_settings")
    for name, value in OLD_VALUES.items():
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, 't')",
            (name, json.dumps(value)),
        )
    return conn, code.id, pipeline.id, reminder.id


def test_the_migration_copies_each_value_into_each_harness(tmp_path: Path) -> None:
    conn, code_id, pipeline_id, reminder_id = _old_database(tmp_path / "db.sqlite")
    conn.executescript((default_source() / MIGRATION).read_text())
    rows = {
        k: json.loads(v)
        for k, v in conn.execute("SELECT key, value FROM app_settings").fetchall()
    }
    expected: dict[str, Any] = {}
    for name, value in OLD_VALUES.items():
        for target in LEGACY_SETTINGS.get(name, (name,)):
            expected[target] = value
    # TASK-231.6 removes this copy again, in its own migration.
    copied = "no_agent_daily_budget_usd"
    expected[copied] = OLD_VALUES["installation_daily_budget_usd"]
    assert rows == expected
    # No old name stays, and the removed settings are gone.
    assert set(rows) & set(LEGACY_SETTINGS) == {copied}
    assert "code_agents" not in rows
    assert "max_workers" not in rows
    # Each scoped name is a setting of this release.
    assert set(rows) - {copied} <= set(setting_names())
    kinds = dict(conn.execute("SELECT id, kind FROM agents").fetchall())
    assert kinds == {code_id: "code", pipeline_id: "pipeline", reminder_id: "code"}
    backup = dict(conn.execute("SELECT key, value FROM harness_settings_backup"))
    assert {k: json.loads(v) for k, v in backup.items()} == {
        k: v for k, v in OLD_VALUES.items() if k in LEGACY_SETTINGS
    }
    # TASK-82.1: an agent with its own commit reminder keeps it. The old
    # default reads as "use the setting", whose default is the same.
    assert (
        store.get_agent(conn, reminder_id).definition.turns.commit_reminder_hours == 12
    )
    assert store.get_agent(conn, code_id).definition.turns.commit_reminder_hours is None
    conn.close()


def test_a_new_agent_gets_the_kind_of_its_first_version(tmp_path: Path) -> None:
    # The trigger of the migration sets agents.kind, so the insert of an
    # agent does not name the column (older schemas in tests keep working).
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    code = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(kind="code")))
    )
    pipe = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(name="Pipe")))
    )
    conn.commit()
    assert store.agent_kinds(conn) == {code.id: "code", pipe.id: "pipeline"}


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
    conn, _code, _pipeline, _reminder = _old_database(tmp_path / "db.sqlite")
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
    conn, _code, _pipeline, _reminder = _old_database(tmp_path / "db.sqlite")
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


async def test_the_effective_settings_of_each_harness_stay(tmp_path: Path) -> None:
    """The effective values of code and pipeline agents after the upgrade
    are the effective values before it."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    conn, code_id, pipeline_id, _reminder = _old_database(data_dir / "hagent.db")
    conn.close()
    async with _started(data_dir) as settings:  # runs the migration
        code, pipeline = settings.harness("code"), settings.harness("pipeline")
        for harness in (code, pipeline):
            assert harness.daily_budget_usd() == 7.5
            assert harness.agent_daily_budget_usd() == 0.75
            assert harness.default_cache_lifetime() == "1h"
            assert harness.workspace_quota_mb() == 250
            assert harness.workspace_max_entries() == 2000
            assert harness.sandbox_limits() == {"cpu_seconds": 40}
            assert harness.sandbox_min_free_disk_mb() == 2048
            assert harness.allowed_models() == ("openai/*",)
            assert harness.job_model("advisor") is None
            assert harness.prompt_text("summary_instructions") == "Keep it short."
            assert harness.decision_models() == [
                {"provider": "openai", "model": "gpt-6-decide"}
            ]
        # TASK-231.6 removed the budget of the calls of no agent.
        assert settings.stored("no_agent_daily_budget_usd") is None
        assert settings.low_credit_threshold_usd() == 3.0
        assert pipeline.prompt_text("review_prompt") == "Review the day."
        assert pipeline.tool_result_threshold_chars() == 9000
        assert pipeline.tool_result_retention_days() == 3
        assert pipeline.rule_backtest_limits() == (20, 60)
        assert code.repo_git_warning_mb() == 900
        assert code.code_retention()["turn_days"] == 100
        assert code.refusal_fallback_model() is None
        assert code.library_skills_default() == ()
        assert settings.pin_targets().services == ("mobile_app_phone",)
        # The extra decision model still reaches the decision client.
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        assert any(m.model == "gpt-6-decide" for m in providers.decision_models)
        assert settings.kind_of is not None
        meter = providers.meter
        assert await meter.kind_of(code_id) == "code"
        assert await meter.kind_of(pipeline_id) == "pipeline"


async def test_an_old_history_entry_restores_into_each_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        service = settings.service()
        db = service._db
        # An old entry holds every old setting name (a full snapshot).
        before: dict[str, Any] = dict.fromkeys(OLD_VALUES)
        after = {**before, "workspace_quota_mb": 400, "review_prompt": "Old prompt."}
        names = ["workspace_quota_mb", "review_prompt"]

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
        assert entry.names == (
            "pipeline.workspace_quota_mb",
            "code.workspace_quota_mb",
            "pipeline.review_prompt",
        )
        await service.update({"code.repo_git_warning_mb": 100})
        changed = await service.restore(
            entry_id, to="after", actor=Actor("person", None)
        )
        # The restore returns the whole snapshot of the entry: the old name
        # repo_git_warning_mb (not set then) resets its scoped name.
        assert changed == {
            "pipeline.workspace_quota_mb",
            "code.workspace_quota_mb",
            "pipeline.review_prompt",
            "code.repo_git_warning_mb",
        }
        assert service.stored("code.workspace_quota_mb") == 400
        assert service.stored("pipeline.workspace_quota_mb") == 400
        assert service.stored("pipeline.review_prompt") == "Old prompt."
        assert service.stored("code.repo_git_warning_mb") is None


# ------------------------------------------------------------------ budgets


def _spec(agent_id: str | None) -> CallSpec:
    return CallSpec(agent_id, "openai", "chat", "gpt-4o-mini", "openai")


async def _agents(settings: SettingsComponent) -> tuple[str, str]:
    """A code agent and a pipeline agent in the agents table."""
    service = settings.service()
    db = service._db

    def run(conn: sqlite3.Connection) -> tuple[str, str]:
        code = store.create_agent(
            conn, store.parse_definition(json.dumps(definition(kind="code")))
        )
        pipeline = store.create_agent(
            conn, store.parse_definition(json.dumps(definition(name="Pipe")))
        )
        return code.id, pipeline.id

    return await db.run(run)


async def test_a_harness_budget_stops_only_the_agents_of_its_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path, agent_daily_budget_usd=10.0) as settings:
        code_id, pipeline_id = await _agents(settings)
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        meter = providers.meter
        # gpt-4o-mini: USD 0.15 per million input tokens.
        await settings.service().update(
            {"pipeline.daily_budget_usd": 0.20, "code.daily_budget_usd": 0.20}
        )
        async with meter.call(_spec(pipeline_id), MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        # The pipeline harness budget has 0.05 left: the next pipeline call
        # does not fit.
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(pipeline_id), MILLION_INPUT):
                pass
        assert (info.value.scope, info.value.payer) == (
            "installation",
            harness_payer("pipeline"),
        )
        [spent] = await meter.spent_budgets(pipeline_id)
        assert (spent.scope, spent.harness, spent.agent_id) == (
            "installation",
            "pipeline",
            None,
        )
        assert spent.to_data()["harness"] == "pipeline"
        # The code agent is not stopped by the pipeline budget.
        assert await meter.spent_budgets(code_id) == []
        async with meter.call(_spec(code_id), MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        # It is stopped by its own harness budget.
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(code_id), MILLION_INPUT):
                pass
        assert info.value.payer == harness_payer("code")
        state = await meter.harness_state(code_id)
        assert state.spent_usd == Decimal("0.15")
        assert state.budget_usd == Decimal("0.2")


async def test_calls_of_no_agent_pay_from_the_budget_of_their_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        code_id, pipeline_id = await _agents(settings)
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        meter = providers.meter
        await settings.service().update({"code.daily_budget_usd": 0.20})
        spec = replace(_spec(None), harness="code")
        async with meter.call(spec, MILLION_INPUT) as call:
            call.complete(MILLION_INPUT)
        with pytest.raises(BudgetExceededError) as info:
            async with meter.call(_spec(code_id), MILLION_INPUT):
                pass
        assert info.value.payer == harness_payer("code")
        assert (await meter.harness_state(pipeline_id)).spent_usd == 0


async def test_an_old_history_entry_of_the_removed_budget_names_no_setting(
    tmp_path: Path,
) -> None:
    """A restore of an entry from before TASK-231.6 raises no budget."""
    async with _started(tmp_path) as settings:
        service = settings.service()
        with pytest.raises(ValueError, match="unknown settings"):
            await service.update({"no_agent_daily_budget_usd": 5.0})
    assert legacy_names(["no_agent_daily_budget_usd", "pin_notify"]) == ("pin_notify",)
    assert legacy_values({"no_agent_daily_budget_usd": 5.0, "pin_notify": None}) == {
        "pin_notify": None
    }


async def test_the_default_agent_budget_is_the_one_of_its_harness(
    tmp_path: Path,
) -> None:
    async with _started(tmp_path) as settings:
        code_id, pipeline_id = await _agents(settings)
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]
        meter = providers.meter
        meter.budget_lookup = None
        await settings.service().update(
            {
                "code.agent_daily_budget_usd": 1.25,
                "pipeline.agent_daily_budget_usd": 0.3,
            }
        )
        assert await meter.agent_budget_usd(code_id) == Decimal("1.25")
        assert await meter.agent_budget_usd(pipeline_id) == Decimal("0.3")


# ------------------------------------------------------------ cross-harness


async def test_a_decision_model_is_known_only_in_its_own_harness(
    tmp_path: Path,
) -> None:
    """A code agent's ``llm.decide`` checks the decision models of the code
    harness, and a pipeline agent those of the pipeline harness."""
    async with _started(tmp_path) as settings:
        code_id, pipeline_id = await _agents(settings)
        # The app takes the kind from the agents component (app.py).
        kinds = {code_id: "code", pipeline_id: "pipeline"}
        settings.kind_of = kinds.__getitem__
        await settings.service().update(
            {
                "pipeline.decision_models": [
                    {"provider": "openai", "model": "decide-pipe-x1"}
                ],
                "code.decision_models": [
                    {"provider": "openai", "model": "decide-code-x1"}
                ],
            }
        )
        providers: ProvidersComponent = settings.providers  # type: ignore[attr-defined]

        def known(model: str, kind: str | None) -> bool:
            return providers.model_known("openai", model, decision=True, kind=kind)

        assert known("decide-code-x1", "code")
        assert not known("decide-code-x1", "pipeline")
        assert known("decide-pipe-x1", "pipeline")
        assert not known("decide-pipe-x1", "code")
        # The built-in decision models stay in each harness.
        assert known("gpt-6-luna", "code")
        assert known("gpt-6-luna", "pipeline")
        # With no harness, the extra models of each harness count.
        assert known("decide-code-x1", None)
        assert known("decide-pipe-x1", None)
        providers.check_decision_allowed("openai", "decide-code-x1", code_id)
        providers.check_decision_allowed("openai", "decide-pipe-x1", pipeline_id)
        with pytest.raises(ModelUnknownError):
            providers.check_decision_allowed("openai", "decide-pipe-x1", code_id)
        with pytest.raises(ModelUnknownError):
            providers.check_decision_allowed("openai", "decide-code-x1", pipeline_id)


async def test_the_turn_runner_reads_the_settings_of_the_agent_harness(
    tmp_path: Path,
) -> None:
    """The turn runner also runs the manual compaction of a code agent
    (``/compact``). Its job model and summary instructions come from the
    harness of the agent, not from the pipeline harness."""
    components = {c.name: c for c in default_components()}
    settings, providers, turns = (
        components["settings"],
        components["providers"],
        components["turns"],
    )
    assert isinstance(settings, SettingsComponent)
    assert isinstance(providers, ProvidersComponent)
    assert isinstance(turns, TurnsComponent)
    providers.has_key = lambda provider: True  # type: ignore[method-assign]
    db = await Database.open(tmp_path / "hagent.db")
    config = Config(
        ha_url="ws://unused.invalid/api/websocket",
        ha_token="unused",  # noqa: S106 - not a secret
        data_dir=tmp_path,
        options={"providers": provider_options()},
    )
    ha = HAClient(config.ha_url, config.ha_token)  # never started
    await settings.start(AppContext(config, db, ha, StateCache(ha), "test"))
    try:
        await settings.service().update(
            {
                "code.job_models": {
                    "chat_compaction": {
                        "provider": "openai",
                        "model": "gpt-6-luna",
                        "reasoning_effort": "high",
                    }
                },
                "code.summary_instructions": "Code summary.",
                "pipeline.summary_instructions": "Pipeline summary.",
            }
        )
        ref = turns.job_default("code", "chat_compaction")
        assert ref is not None
        assert (ref.model, ref.reasoning_effort) == ("gpt-6-luna", "high")
        # The pipeline harness has no job models.
        assert turns.job_default("pipeline", "chat_compaction") is None
        assert turns.prompt_settings is not None
        code_prompts = turns.prompt_settings("code")
        pipeline_prompts = turns.prompt_settings("pipeline")
        assert code_prompts is not None
        assert pipeline_prompts is not None
        assert code_prompts("summary_instructions") == "Code summary."
        assert pipeline_prompts("summary_instructions") == "Pipeline summary."
    finally:
        await settings.stop()
        await db.close()
