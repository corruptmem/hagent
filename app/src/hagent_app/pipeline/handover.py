"""The one-off handover of old review models to model-call handlers.

Before task-51.1, a definition could name a review model (``models.review``)
that differed from its chat model. Migration 1300 removed it: the old review
loop became a cron schedule item with ``review: true``, and review turns
run on the fallback model. The migration kept the review model as an entry
of the model allowlist (removed in TASK-157), and wrote the notice
``migration_1300_unused_review_models`` (agent ID, name and
``provider/model``) in ``app_info``.

``hand_over_reviews`` runs once at start (``PipelineComponent.start``),
before the notice is logged and deleted. For each agent of the notice that
still has its migrated review schedule item, in one transaction:

1. It adds an active **model-call handler** at the first position. The
   handler uses the old review model, the old review prompt as its
   instructions (the old ``wake_up.note`` of the agent, which the TASK-160
   migration kept in its backup, else the effective wake-up note), and
   every tool that the core turns on (``tools: ["*"]``). It matches only
   the invocations of that schedule item (``data.schedule.id``).
2. It changes the schedule item into a time trigger with ``deliver =
   "code"`` and no review mark (TASK-160; before it: no ``review:
   true``), and a note that names the handover. The cron expression
   stays, so the cadence stays. The item is ``protected``: the agent
   cannot change its cadence, so it cannot make the expensive model run
   more often (``SchedulerComponent.update_item``).
3. It records a pipeline version with the author ``migration``.

The review cadence and the review model therefore both stay. If the handler
fails or declines, the fallback gets the invocation with the reason, as for
any handler. An agent without its migrated schedule item (the agent deleted
it, or reviews were off) gets no handler: the notice is only logged.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from hagent_app.agents.models import Agent
from hagent_app.agents.prompts import PromptSettings, effective_prompt
from hagent_app.agents.store import find_agent
from hagent_app.pipeline import store
from hagent_app.pipeline.rules.spec import MAX_HANDLER_INSTRUCTIONS, RuleSpec
from hagent_app.pipeline.rules.store import insert_handler
from hagent_app.storage import Database, transaction

_LOG = logging.getLogger(__name__)

NOTICE_KEY = "migration_1300_unused_review_models"
# The note of the review schedule items that migration 1300 made.
MIGRATED_NOTE = "The review schedule of the old definition (migration 1300)."
HANDED_OVER_NOTE = (
    "The review schedule of the old definition (migration 1300). A model-call "
    "handler on the old review model answers it (task-51.3)."
)
MAX_TOKENS = 2_000_000
TIMEOUT_SECONDS = 1800


def read_notice(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The entries of the notice of migration 1300, without deleting it."""
    row = conn.execute(
        "SELECT value FROM app_info WHERE key = ?", (NOTICE_KEY,)
    ).fetchone()
    if row is None:
        return []
    data = json.loads(row[0])
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


def review_item(conn: sqlite3.Connection, agent_id: str) -> tuple[str, str] | None:
    """The ID and cron of the migrated review schedule item, or ``None``."""
    rows = conn.execute(
        "SELECT id, spec FROM scheduler_items WHERE agent_id = ?"
        " AND kind IN ('schedule', 'trigger') ORDER BY created_at",
        (agent_id,),
    ).fetchall()
    for item_id, text in rows:
        spec = json.loads(text)
        if not isinstance(spec, dict) or spec.get("note") != MIGRATED_NOTE:
            continue
        # The form before TASK-160 (``review: true``) and the trigger form
        # that the TASK-160 migration made of it.
        old = spec.get("review") is True and spec.get("type") == "cron"
        new = (
            spec.get("type") == "time"
            and (spec.get("deliver") == "conversation" or spec.get("review") is True)
            and isinstance(spec.get("cron"), str)
        )
        if old or new:
            return str(item_id), str(spec["cron"])
    return None


def wake_instructions(conn: sqlite3.Connection, agent_id: str) -> str | None:
    """The old wake-up note of the agent (``wake_up.note``), which the
    TASK-160 migration removed from the definition, or ``None``. It holds
    the old review prompt. The source is the backup of the migration for
    the current version, else the instructions of the migrated review item
    or of the wake trigger."""
    with contextlib.suppress(sqlite3.OperationalError):
        # The backup table exists only after the migration.
        found = conn.execute(
            "SELECT json_extract(b.wake_up, '$.note')"
            " FROM trigger_wake_up_backup AS b JOIN agents AS a"
            " ON b.row_key = json_array(a.id, a.current_version)"
            " WHERE b.tbl = 'agent_versions' AND a.id = ?"
            " AND json_type(b.wake_up, '$.note') = 'text'",
            (agent_id,),
        ).fetchone()
        if found is not None and isinstance(found[0], str):
            return found[0]
    row = conn.execute(
        "SELECT json_extract(spec, '$.instructions') FROM scheduler_items"
        " WHERE agent_id = ? AND json_type(spec, '$.instructions') = 'text'"
        " AND (json_extract(spec, '$.note') = ? OR id = 'wakeup-' || agent_id)"
        " ORDER BY id = 'wakeup-' || agent_id LIMIT 1",
        (agent_id, MIGRATED_NOTE),
    ).fetchone()
    return row[0] if row is not None and isinstance(row[0], str) else None


def handler_spec(
    agent: Agent, model: str, item_id: str, instructions: str
) -> dict[str, Any] | None:
    """The spec of the review handler, or ``None`` if it is not valid."""
    provider, _, name = model.partition("/")
    budget = agent.definition.budget
    data: dict[str, Any] = {
        "name": "Review on the old review model",
        "description": (
            "Made at the upgrade to the pipeline (task-51.3): the old review "
            f"model {model} answers the old review schedule."
        ),
        "match": (
            "{{ source == 'schedule' and data.schedule.id == '" + item_id + "' }}"
        ),
        "action": {
            "type": "model",
            "model": {"provider": provider, "model": name},
            "instructions": instructions[:MAX_HANDLER_INSTRUCTIONS],
            "tools": ["*"],
            "max_tool_calls": min(budget.tool_calls_limit, 100),
            "max_tokens": min(budget.tokens_limit, MAX_TOKENS),
            "timeout_seconds": TIMEOUT_SECONDS,
        },
    }
    try:
        return RuleSpec.model_validate(data).to_data()
    except ValidationError:
        return None


async def hand_over_reviews(
    db: Database, prompt_settings: PromptSettings | None = None
) -> list[dict[str, Any]]:
    """Give each old review model its review handler. Return what was made.

    It does not delete the notice: the caller logs and deletes it. A second
    call finds no migrated schedule item, so it makes nothing.
    """
    entries = await db.run(read_notice)
    plans: list[tuple[str, str, Callable[[str], dict[str, Any] | None]]] = []
    for entry in entries:
        agent_id, model = entry.get("agent_id"), entry.get("model")
        if not isinstance(agent_id, str) or not isinstance(model, str):
            continue
        agent = await db.run(lambda c, a=agent_id: find_agent(c, a))  # type: ignore[misc]
        if agent is None:
            continue
        text = (
            await db.run(
                lambda c, a=agent_id: wake_instructions(c, a)  # type: ignore[misc]
            )
            or effective_prompt(agent.definition, "review_prompt", prompt_settings).text
        )

        def build(
            item_id: str, agent: Agent = agent, model: str = model, text: str = text
        ) -> dict[str, Any] | None:
            return handler_spec(agent, model, item_id, text)

        plans.append((agent_id, model, build))

    def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        made: list[dict[str, Any]] = []
        with transaction(conn):
            for agent_id, model, build in plans:
                found = review_item(conn, agent_id)
                if found is None:
                    continue
                item_id, cron = found
                spec = build(item_id)
                if spec is None:
                    _LOG.warning("cannot build the review handler of %s", agent_id)
                    continue
                handler_id = insert_handler(
                    conn, agent_id, spec, state="active", first=True
                )
                conn.execute(
                    "UPDATE scheduler_items SET kind = 'trigger', spec = ?,"
                    " updated_at ="
                    " strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now') WHERE id = ?",
                    (
                        json.dumps(
                            {
                                "type": "time",
                                "cron": cron,
                                "deliver": "code",
                                "note": HANDED_OVER_NOTE,
                                "protected": True,
                            },
                            sort_keys=True,
                        ),
                        item_id,
                    ),
                )
                store.record(
                    conn,
                    agent_id,
                    reason=(
                        f"upgrade: the old review model {model} answers the "
                        f"review schedule {item_id} (handler {handler_id})"
                    ),
                    author="migration",
                )
                made.append(
                    {
                        "agent_id": agent_id,
                        "handler_id": handler_id,
                        "schedule_id": item_id,
                        "model": model,
                    }
                )
        return made

    return await db.run(run)
