"""Migration 1300: agent core and pipeline (task-51.1, ADR 2026-11-22).

The test builds a database at migration 1170 (the schema of the live
installation), fills it with rows in the shape that the app wrote before
task-51.1, applies migration 1300, and checks the result:

- every stored definition (each version and the built-in copy) is a valid
  core;
- the old review settings map to the minimum wake-up;
- the decision and review models go to the model allowlist (a later
  migration of TASK-157 moves it to a backup table), and the decision
  model goes to the pipeline settings;
- the rules become rule handlers in their order, versions and states;
- the old result fallback becomes ``on_failure``;
- ``review_next`` goes.

``fixtures/migration_1300/old_definition.json`` is the default definition
that the app wrote before task-51.1 (every field, as ``to_json`` wrote it).
"""

from __future__ import annotations

import copy
import json
import sqlite3
from datetime import UTC
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition, DecisionModelRef
from hagent_app.agents.pipeline import PipelineConfig
from hagent_app.agents.store import find_agent, find_version
from hagent_app.pipeline.component import take_review_model_notice
from hagent_app.scheduler.cron import cron_trigger
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from hagent_app.tools.store_tools import TimeTriggerSpec

OLD = json.loads(
    (
        Path(__file__).parent / "fixtures" / "migration_1300" / "old_definition.json"
    ).read_text(encoding="utf-8")
)
DECISION = {"provider": "openai", "model": "gpt-6-luna"}
REVIEW_MODEL = {
    "provider": "openrouter",
    "model": "x/review",
    "reasoning_effort": "high",
}
NOW = "2026-11-01T00:00:00+00:00"


def _old(**changes: Any) -> dict[str, Any]:
    data = copy.deepcopy(OLD)
    for key, value in changes.items():
        target = data
        *parents, last = key.split("__")
        for part in parents:
            target = target[part]
        if value is _DROP:
            del target[last]
        else:
            target[last] = value
    result: dict[str, Any] = data
    return result


_DROP = object()


def _db_at_1170(tmp_path: Path) -> sqlite3.Connection:
    """A database like the live one: every migration up to 1170, and 1310.

    The live installation applied 1310 (task-51.2) before 1300 existed, so
    the runner applies 1300 after 1310 there.
    """
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        number = int(item.name[:4]) if item.name.endswith(".sql") else 0
        if number and (number <= 1170 or number == 1310):
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _agent(
    conn: sqlite3.Connection,
    agent_id: str,
    versions: list[dict[str, Any]],
    *,
    deleted: bool = False,
    builtin: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at,"
        " deleted_at, builtin_definition, builtin_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            versions[-1]["name"],
            len(versions),
            NOW,
            NOW,
            NOW if deleted else None,
            None if builtin is None else json.dumps(builtin),
            None if builtin is None else "admin",
        ),
    )
    for n, data in enumerate(versions, start=1):
        conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (agent_id, n, json.dumps(data), "create" if n == 1 else "edit", NOW),
        )


def _rule(  # noqa: PLR0913
    conn: sqlite3.Connection,
    agent_id: str,
    rule_id: str,
    position: int,
    state: str,
    *,
    versions: int = 1,
    current: int | None = None,
    deleted: bool = False,
) -> None:
    conn.execute(
        "INSERT INTO rules (id, agent_id, position, state, current_version,"
        " latest_version, created_at, updated_at, deleted_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            rule_id,
            agent_id,
            position,
            state,
            current or versions,
            versions,
            NOW,
            NOW,
            NOW if deleted else None,
        ),
    )
    for v in range(1, versions + 1):
        conn.execute(
            "INSERT INTO rule_versions (rule_id, version, spec, created_at)"
            " VALUES (?, ?, '{}', ?)",
            (rule_id, v, NOW),
        )
        conn.execute(
            "INSERT INTO rule_stats (rule_id, version, matched) VALUES (?, ?, 3)",
            (rule_id, v),
        )


@pytest.fixture
def migrated(tmp_path: Path) -> sqlite3.Connection:
    conn = _db_at_1170(tmp_path)
    heating_v1 = _old(name="Heating", models__review=_DROP)
    del heating_v1["review"]["max_interval_seconds"]
    heating_v3 = _old(
        name="Heating",
        instructions="Keep the rooms warm.",
        models__decision=DECISION,
        models__review=REVIEW_MODEL,
        review__prompt="Check the heating rules.",
        tools__self=True,
    )
    _agent(
        conn,
        "a" * 32,
        [heating_v1, _old(name="Heating", models__decision=DECISION), heating_v3],
    )
    # Rules in all four states, out of insertion order, and a deleted one.
    _rule(conn, "a" * 32, "r-active", 2, "active", versions=3, current=2)
    _rule(conn, "a" * 32, "r-draft", 0, "draft")
    _rule(conn, "a" * 32, "r-shadow", 1, "shadow", versions=2)
    _rule(conn, "a" * 32, "r-off", 3, "off")
    _rule(conn, "a" * 32, "r-gone", 4, "active", deleted=True)

    flexible = _old(
        name="Lights",
        models__decision=DECISION,
        models__review={"provider": "openai", "model": "gpt-6-luna"},
        review__mode="flexible",
        review__default_interval_seconds=7200,
        review__min_interval_seconds=3600,
        review__max_interval_seconds=172_800,
    )
    # App 0.3.8 (task-51.2) wrote the fallback skills: they stay.
    flexible["skills"] = [{"name": "light-review", "version": 2}]
    flexible["tools"]["skill"] = True
    _agent(conn, "b" * 32, [flexible])
    conn.execute(
        "INSERT INTO review_next (agent_id, due_at, reason, note, data, base_at,"
        " last_review_at, updated_at) VALUES (?, ?, 'agent', 'n', NULL, ?, ?, ?)",
        ("b" * 32, NOW, NOW, NOW, NOW),
    )

    admin = _old(
        name="Admin agent",
        review__enabled=False,
        fallback={"mode": "fixed", "value": {"target": 18}},
        tools__manage=True,
    )
    _agent(conn, "c" * 32, [admin], builtin=admin)

    gone = _old(name="Old", review__enabled=True)
    _agent(conn, "d" * 32, [gone], deleted=True)

    # More review cadences: a custom cron, and flexible intervals that are
    # whole hours, whole days, whole minutes, and not whole.
    # Its review model is the chat model: no notice.
    _agent(
        conn,
        "e" * 32,
        [
            _old(
                name="Cron",
                review__cron="*/30 6-22 * * 1-5",
                models__review={"provider": "openai", "model": "gpt-5-mini"},
            )
        ],
    )
    for agent_id, seconds in (
        ("1" * 32, 21_600),
        ("2" * 32, 2 * 86_400),
        ("3" * 32, 900),
        ("4" * 32, 5_400),
        ("5" * 32, 3_590),
        ("6" * 32, 85_000),
    ):
        _agent(
            conn,
            agent_id,
            [
                _old(
                    name=f"Flexible {seconds}",
                    review__mode="flexible",
                    review__default_interval_seconds=seconds,
                    review__min_interval_seconds=300,
                    review__max_interval_seconds=30 * 86_400,
                )
            ],
        )

    # Later migrations (1320 of task-51.3, 1330 of task-51.4) run after 1300.
    assert migrate(conn)[:2] == [1300, 1320]
    return conn


def _definition(conn: sqlite3.Connection, agent_id: str, version: int) -> Any:
    found = find_version(conn, agent_id, version)
    assert found is not None
    return found.definition


def test_every_stored_definition_is_a_valid_core(
    migrated: sqlite3.Connection,
) -> None:
    rows = migrated.execute(
        "SELECT agent_id, version, definition FROM agent_versions"
    ).fetchall()
    assert len(rows) == 13
    for _agent_id, _version, text in rows:
        data = json.loads(text)
        assert "review" not in data
        assert "fallback" not in data
        assert "decision" not in data["models"]
        assert "review" not in data["models"]
        AgentDefinition.from_json(text)
    builtin = migrated.execute(
        "SELECT builtin_definition FROM agents WHERE id = ?", ("c" * 32,)
    ).fetchone()[0]
    core = AgentDefinition.from_json(builtin)
    assert "wake_up" not in json.loads(builtin)
    assert core.on_failure.mode == "fixed"
    assert core.on_failure.value == {"target": 18}
    # Unchanged fields stay.
    current = _definition(migrated, "a" * 32, 3)
    assert current.instructions == "Keep the rooms warm."
    assert current.tools.self_ is True
    assert current.models.chat.model == "gpt-5-mini"
    assert current.skills == ()


def _wake_triggers(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    return {
        agent_id: json.loads(spec)
        for agent_id, spec in conn.execute(
            "SELECT agent_id, spec FROM scheduler_items"
            " WHERE id = 'wakeup-' || agent_id"
        )
    }


def test_the_review_settings_map_to_a_wake_trigger(
    migrated: sqlite3.Connection,
) -> None:
    """Migration 1300 mapped the review settings to the minimum wake-up.
    Migration 20261205122555 (TASK-160) makes the wake-up of the current
    version of each live agent a conversation trigger."""
    wakes = _wake_triggers(migrated)
    # Mode cron (the default daily review): a daily wake-up, and the
    # review prompt becomes the instructions.
    assert wakes["a" * 32] == {
        "type": "time",
        "every_seconds": 86_400,
        "deliver": "conversation",
        "instructions": "Check the heating rules.",
        "note": "The minimum wake-up of the core (TASK-160).",
    }
    # Mode flexible: the maximum interval keeps the old guarantee.
    lights = _definition(migrated, "b" * 32, 1)
    assert [(r.name, r.version) for r in lights.skills] == [("light-review", 2)]
    assert lights.tools.skill is True
    assert wakes["b" * 32]["every_seconds"] == 172_800
    assert "instructions" not in wakes["b" * 32]
    # Reviews off: no wake-up. A deleted agent: no trigger.
    assert "c" * 32 not in wakes
    assert "d" * 32 not in wakes
    # The backup keeps each old wake_up, also of an old version.
    backup = {
        key: json.loads(value)
        for key, value in migrated.execute(
            "SELECT row_key, wake_up FROM trigger_wake_up_backup"
            " WHERE tbl = 'agent_versions'"
        )
    }
    assert (
        backup[json.dumps(["a" * 32, 1], separators=(",", ":"))]["min_interval_seconds"]
        == 86_400
    )
    assert (
        backup[json.dumps(["d" * 32, 1], separators=(",", ":"))]["min_interval_seconds"]
        == 86_400
    )
    tables = {
        r[0]
        for r in migrated.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "review_next" not in tables
    assert "pipeline_versions" in tables


def test_the_other_models_go_to_the_allowlist(migrated: sqlite3.Connection) -> None:
    """Migration 1300 wrote the allowlist. Migration 20261205011930
    (TASK-157) removes it from each definition and keeps a backup."""
    backup = {
        json.loads(key)[0][:1] + str(json.loads(key)[1]): [
            (m["provider"], m["model"]) for m in json.loads(models)
        ]
        for key, models in migrated.execute(
            "SELECT row_key, models FROM guardrail_models_backup"
            " WHERE tbl = 'agent_versions'"
        )
    }
    assert backup["a3"] == [("openai", "gpt-6-luna"), ("openrouter", "x/review")]
    # The same decision and review model make one entry.
    assert backup["b1"] == [("openai", "gpt-6-luna")]
    # No other model: an empty allowlist, so no backup.
    assert "c1" not in backup
    assert "a1" not in backup
    left = migrated.execute(
        "SELECT COUNT(*) FROM agent_versions"
        " WHERE json_type(definition, '$.guardrails.models') IS NOT NULL"
    ).fetchone()[0]
    assert left == 0


def test_the_rules_become_rule_handlers_and_decision_rules_keep_their_model(
    migrated: sqlite3.Connection,
) -> None:
    agent = find_agent(migrated, "a" * 32)
    assert agent is not None
    assert agent.pipeline_version == 1
    handlers = [(h.rule_id, h.version, h.state) for h in agent.pipeline.handlers]
    assert handlers == [
        ("r-draft", 1, "draft"),
        ("r-shadow", 2, "shadow"),
        ("r-active", 2, "active"),
        ("r-off", 1, "off"),
    ]
    # The decision model of the current definition is the decision model
    # of the pipeline: decision rules still run.
    ref = agent.pipeline.settings.decision_model
    assert ref == DecisionModelRef.model_validate(DECISION)
    row = migrated.execute(
        "SELECT reason, author FROM pipeline_versions WHERE agent_id = ?",
        ("a" * 32,),
    ).fetchone()
    assert row[1] == "migration"
    # An agent with no rules and no decision model has an empty pipeline.
    admin = find_agent(migrated, "c" * 32)
    assert admin is not None
    assert admin.pipeline == PipelineConfig()
    assert admin.pipeline_version == 1
    # The rule tables keep every row.
    assert migrated.execute("SELECT COUNT(*) FROM rule_versions").fetchone()[0] == 8
    assert migrated.execute("PRAGMA foreign_key_check").fetchall() == []


def _review_items(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    items: dict[str, list[dict[str, Any]]] = {}
    for agent_id, kind, spec, enabled, run_at in conn.execute(
        "SELECT agent_id, kind, spec, enabled, run_at FROM scheduler_items"
        " WHERE id != 'wakeup-' || agent_id"
    ):
        assert (kind, enabled, run_at) == ("trigger", 1, None)
        items.setdefault(agent_id, []).append(json.loads(spec))
    return items


def test_the_old_review_loop_becomes_a_review_schedule(
    migrated: sqlite3.Connection,
) -> None:
    """Each live agent with reviews on keeps its cadence as a cron schedule
    with review: true (no self group needed); the wake-up stays too. Since
    TASK-160 the schedule is a time trigger with code delivery and the
    review mark."""
    items = _review_items(migrated)
    crons = {agent_id: [i["cron"] for i in found] for agent_id, found in items.items()}
    assert crons == {
        "a" * 32: ["0 4 * * *"],  # mode cron, the default expression
        "b" * 32: ["0 */2 * * *"],  # flexible, 7200 seconds
        "e" * 32: ["*/30 6-22 * * 1-5"],  # mode cron, its own expression
        "1" * 32: ["0 */6 * * *"],  # flexible, 21600 seconds
        "2" * 32: ["0 4 */2 * *"],  # flexible, two days
        "3" * 32: ["*/15 * * * *"],  # flexible, 900 seconds
        "4" * 32: ["0 */2 * * *"],  # flexible, 5400 seconds rounds to 2 h
        # Rounding moves up a unit, never to */60 minutes or */24 hours.
        "5" * 32: ["0 */1 * * *"],  # flexible, 3590 seconds
        "6" * 32: ["0 4 * * *"],  # flexible, 85000 seconds
    }
    # Reviews off (c) and the deleted agent (d) get no item.
    for found in items.values():
        [spec] = found
        assert spec["type"] == "time"
        assert (spec["deliver"], spec["review"]) == ("code", True)
        # The spec passes the check of the self tools, and the scheduler
        # can build its trigger.
        assert TimeTriggerSpec.model_validate(spec).review is True
        cron_trigger(spec["cron"], UTC)
    # The review turns get the old review prompt as instructions of the
    # wake trigger.
    assert _wake_triggers(migrated)["a" * 32]["instructions"] == (
        "Check the heating rules."
    )


def test_invocations_get_the_pipeline_columns(migrated: sqlite3.Connection) -> None:
    columns = {r[1] for r in migrated.execute("PRAGMA table_info(invocations)")}
    assert {"pipeline_version", "handler_chain"} <= columns


def test_the_unused_review_model_is_noted(migrated: sqlite3.Connection) -> None:
    """Review fix: Inspect (pipeline history) and the app log name the review
    model that the migration stopped using."""
    reason = migrated.execute(
        "SELECT reason FROM pipeline_versions WHERE agent_id = ?", ("a" * 32,)
    ).fetchone()[0]
    assert "the review model openrouter/x/review is no longer used" in reason
    assert "until a scheduled model-call handler" in reason
    entries = take_review_model_notice(migrated)
    assert {(e["agent_id"], e["model"]) for e in entries} == {
        ("a" * 32, "openrouter/x/review"),
        ("b" * 32, "openai/gpt-6-luna"),
    }
    same = migrated.execute(
        "SELECT reason FROM pipeline_versions WHERE agent_id = ?", ("e" * 32,)
    ).fetchone()[0]
    assert "review model" not in same
    # Logged once: the notice is gone after the first start.
    assert take_review_model_notice(migrated) == []


def test_the_tool_result_collapse_settings_stay(tmp_path: Path) -> None:
    """A definition of app 0.3.10 (task-48) keeps tool_results.collapse,
    keep_full and collapse_unverified_providers in the core."""
    conn = _db_at_1170(tmp_path)
    collapse = {
        "collapse": False,
        "keep_full": 3,
        "collapse_unverified_providers": True,
    }
    _agent(conn, "f" * 32, [_old(name="Collapse", tool_results=collapse)])
    migrate(conn)
    results = _definition(conn, "f" * 32, 1).tool_results
    assert (results.collapse, results.keep_full) == (False, 3)
    assert results.collapse_unverified_providers is True
