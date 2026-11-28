"""SQL access for pipeline versions (ADR 2026-11-22, migration 1300).

The pipeline of an agent is one versioned configuration
(``agents/pipeline.py``). The latest row of ``pipeline_versions`` is the
current version. A version never changes. A rollback adds a new version
with the content of an older one.

The rule tables are the working copy of the rule handlers. Each write to
them (``rules/store.py``) calls ``record`` in the same transaction, so the
history never misses a change. ``record`` adds no version when nothing
changed. ``rollback`` is the only other writer of the rule tables: it sets
the order, the current version, the state and the delete marker of each
rule back to an older pipeline version.

Each function takes an open connection and runs on the database worker
thread. The caller supplies the transaction where a function says so.

**Authors.** ``author`` names who made a change: ``agent`` (the agent
itself, through the ``self`` tools), ``agent:<ID>`` (another agent, through
the ``manage`` tools), ``user`` (the management UI), ``migration`` or
``app`` (the default). ``pipeline/author.py`` holds the context variable
that carries it to the rule store.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from hagent_app import json_text
from hagent_app.agents.pipeline import (
    EMPTY_PIPELINE,
    PipelineConfig,
    PipelineSettings,
    RuleHandler,
    config_errors,
)
from hagent_app.tools.stores import StoreError

MAX_REASON = 500
# The window of guardrails.max_pipeline_changes_per_day (task-51.4).
CHANGE_WINDOW = timedelta(hours=24)


class PipelineError(StoreError):
    """A pipeline request that the store refuses. ``code`` is stable.

    It is a ``StoreError``, so the tool executor returns the code to the
    model.
    """


def _now() -> str:
    return datetime.now(UTC).isoformat()


def current(conn: sqlite3.Connection, agent_id: str) -> tuple[int, PipelineConfig]:
    """The current version number and configuration. ``(0, empty)`` if none."""
    row = conn.execute(
        "SELECT version, config FROM pipeline_versions WHERE agent_id = ?"
        " ORDER BY version DESC LIMIT 1",
        (agent_id,),
    ).fetchone()
    if row is None:
        return 0, EMPTY_PIPELINE
    return int(row[0]), PipelineConfig.from_data(json.loads(row[1]))


def live_handlers(conn: sqlite3.Connection, agent_id: str) -> tuple[RuleHandler, ...]:
    """The rule handlers of the working copy (the rule tables), in order."""
    rows = conn.execute(
        "SELECT id, current_version, state FROM rules"
        " WHERE agent_id = ? AND deleted_at IS NULL ORDER BY position",
        (agent_id,),
    ).fetchall()
    return tuple(
        RuleHandler(rule_id=str(r[0]), version=int(r[1]), state=r[2]) for r in rows
    )


def handler_views(conn: sqlite3.Connection, agent_id: str) -> list[dict[str, Any]]:
    """The handlers of the working copy, in order, with type, name and model.

    ``type`` is the handler type of the current version (``rules/spec.py``):
    ``rule``, ``decision`` or ``model``. ``model`` is the model of a
    decision-model or model-call handler, if it names one.
    """
    # Imported here: the rules package imports this module (import cycle).
    from hagent_app.rules.spec import handler_type_of  # noqa: PLC0415

    rows = conn.execute(
        "SELECT r.id, r.current_version, r.state, v.spec FROM rules r"
        " JOIN rule_versions v ON v.rule_id = r.id AND v.version = r.current_version"
        " WHERE r.agent_id = ? AND r.deleted_at IS NULL ORDER BY r.position",
        (agent_id,),
    ).fetchall()
    views: list[dict[str, Any]] = []
    for row in rows:
        spec = json.loads(row[3])
        action = spec.get("action") if isinstance(spec, dict) else None
        model = action.get("model") if isinstance(action, dict) else None
        views.append(
            {
                "id": str(row[0]),
                "type": handler_type_of(spec),
                "name": spec.get("name") if isinstance(spec, dict) else None,
                "version": int(row[1]),
                "state": row[2],
                "model": model if isinstance(model, dict) else None,
            }
        )
    return views


def record(  # noqa: PLR0913 - keyword-only options
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    reason: str,
    author: str,
    settings: PipelineSettings | None = None,
    changes: int = 1,
) -> int | None:
    """Add a version if the pipeline changed. Return its number, or None.

    The new version holds the handlers of the working copy, and
    ``settings`` or else the settings of the current version. ``changes``
    is the number of handler changes in the version (``self.change_pipeline``
    makes several in one version); the daily change limit counts them.
    Call it in the transaction of the change.
    """
    version, config = current(conn, agent_id)
    new = PipelineConfig(
        handlers=live_handlers(conn, agent_id),
        settings=config.settings if settings is None else settings,
    )
    if new == config:
        return None
    count = max(changes, 1)
    if author in own_authors(agent_id):
        _check_change_limit(conn, agent_id, count)
    number = version + 1
    conn.execute(
        "INSERT INTO pipeline_versions (agent_id, version, config, reason, author,"
        " created_at, changes) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            number,
            json_text.dumps(new.to_data(), sort_keys=True),
            reason[:MAX_REASON],
            author,
            _now(),
            count,
        ),
    )
    return number


def _version_data(row: sqlite3.Row, *, config: bool) -> dict[str, Any]:
    data: dict[str, Any] = {
        "version": int(row["version"]),
        "reason": row["reason"],
        "author": row["author"],
        "created_at": row["created_at"],
    }
    if config:
        data["config"] = json.loads(row["config"])
    else:
        handlers = json.loads(row["config"]).get("handlers", [])
        data["handlers"] = len(handlers)
    return data


def list_versions(
    conn: sqlite3.Connection, agent_id: str, *, limit: int = 100
) -> list[dict[str, Any]]:
    """The versions of the pipeline, newest first, without the configuration."""
    rows = conn.execute(
        "SELECT * FROM pipeline_versions WHERE agent_id = ?"
        " ORDER BY version DESC LIMIT ?",
        (agent_id, limit),
    ).fetchall()
    return [_version_data(r, config=False) for r in rows]


def get_version(
    conn: sqlite3.Connection, agent_id: str, version: int
) -> dict[str, Any] | None:
    """One version with its configuration, or ``None``."""
    row = conn.execute(
        "SELECT * FROM pipeline_versions WHERE agent_id = ? AND version = ?",
        (agent_id, version),
    ).fetchone()
    return None if row is None else _version_data(row, config=True)


def config_of(
    conn: sqlite3.Connection, agent_id: str, version: int
) -> PipelineConfig | None:
    """The configuration of one version. Version 0 is the empty pipeline."""
    if version == 0:
        return EMPTY_PIPELINE
    found = get_version(conn, agent_id, version)
    return None if found is None else PipelineConfig.from_data(found["config"])


def diff(old: PipelineConfig, new: PipelineConfig) -> dict[str, Any]:
    """The difference between two configurations.

    ``handlers`` lists the added, removed and changed handlers (by handler
    ID), and the order if it changed. ``settings`` holds the old and new
    settings if they differ, else ``None``.
    """
    before = {h.id: h for h in old.handlers}
    after = {h.id: h for h in new.handlers}
    changed = [
        {
            "id": key,
            "from": before[key].model_dump(mode="json"),
            "to": after[key].model_dump(mode="json"),
        }
        for key in after
        if key in before and before[key] != after[key]
    ]
    kept_old = [h.id for h in old.handlers if h.id in after]
    kept_new = [h.id for h in new.handlers if h.id in before]
    return {
        "handlers": {
            "added": [
                h.model_dump(mode="json") for h in new.handlers if h.id not in before
            ],
            "removed": [
                h.model_dump(mode="json") for h in old.handlers if h.id not in after
            ],
            "changed": changed,
            "order": None
            if kept_old == kept_new
            else {
                "from": [h.id for h in old.handlers],
                "to": [h.id for h in new.handlers],
            },
        },
        "settings": None
        if old.settings == new.settings
        else {
            "from": old.settings.model_dump(mode="json"),
            "to": new.settings.model_dump(mode="json"),
        },
    }


def rollback(  # noqa: PLR0913 - keyword-only options
    conn: sqlite3.Connection,
    agent_id: str,
    version: int,
    *,
    reason: str,
    author: str,
    adjusted: PipelineConfig | None = None,
) -> dict[str, Any]:
    """Make the content of an older version current again. Raise ``PipelineError``.

    ``adjusted`` replaces the content of the target version: the same
    handlers with other states, or other settings. The automatic rollback
    uses it to leave out what the current core forbids (task-51.4). The
    caller checks the core (``check_core``).

    Each rule of the target version gets back its position, current version
    and state, and a deleted rule comes back. A rule that the target
    version does not hold is deleted: its versions and statistics stay, so
    a later rollback can bring it back. The settings come back too. Run it
    in a transaction. Return the new version number (or the current one
    if nothing changed) and the diff.
    """
    number, now_config = current(conn, agent_id)
    target = config_of(conn, agent_id, version)
    if target is None or version > number:
        raise PipelineError("unknown_version", f"the pipeline has no version {version}")
    if adjusted is not None:
        target = adjusted
    now = _now()
    wanted = {h.rule_id for h in target.handlers}
    for position, handler in enumerate(target.handlers):
        row = conn.execute(
            "SELECT 1 FROM rule_versions v JOIN rules r ON r.id = v.rule_id"
            " WHERE r.agent_id = ? AND v.rule_id = ? AND v.version = ?",
            (agent_id, handler.rule_id, handler.version),
        ).fetchone()
        if row is None:
            raise PipelineError(
                "missing_rule",
                f"rule {handler.rule_id} version {handler.version} does not exist",
            )
        conn.execute(
            "UPDATE rules SET position = ?, current_version = ?, state = ?,"
            " deleted_at = NULL, updated_at = ? WHERE id = ? AND agent_id = ?",
            (
                position,
                handler.version,
                handler.state,
                now,
                handler.rule_id,
                agent_id,
            ),
        )
    for rule_id in {h.rule_id for h in live_handlers(conn, agent_id)} - wanted:
        conn.execute(
            "UPDATE rules SET deleted_at = ?, state = 'off', updated_at = ?"
            " WHERE id = ? AND agent_id = ?",
            (now, now, rule_id, agent_id),
        )
    text = f"rollback to version {version}"
    if reason.strip():
        text += f": {reason.strip()}"
    new_number = record(
        conn, agent_id, reason=text, author=author, settings=target.settings
    )
    return {
        "version": number if new_number is None else new_number,
        "rolled_back_to": version,
        "changed": new_number is not None,
        "diff": diff(now_config, target),
    }


def change_settings(
    conn: sqlite3.Connection,
    agent_id: str,
    settings: PipelineSettings,
    *,
    reason: str,
    author: str,
) -> int | None:
    """Set the settings of the pipeline. Run it in a transaction."""
    return record(conn, agent_id, reason=reason, author=author, settings=settings)


def is_agent_author(author: str) -> bool:
    """True for a change by an agent: ``agent`` or ``agent:<ID>``."""
    return author == "agent" or author.startswith("agent:")


def own_authors(agent_id: str) -> tuple[str, str]:
    """The authors of a change by the agent itself.

    ``agent`` through its ``self`` tools, and ``agent:<its own ID>`` through
    its ``manage`` item tools on its own agent.
    """
    return "agent", f"agent:{agent_id}"


def changes_since(conn: sqlite3.Connection, agent_id: str, since: str) -> int:
    """The number of changes that the agent itself made since ``since``.

    A version counts its handler changes (column ``changes``, migration
    1330). Versions of other agents (``agent:<other ID>``, through the ``manage``
    tools, each under approval), the user, the app and the migration do not
    count.
    """
    row = conn.execute(
        "SELECT COALESCE(SUM(changes), 0) FROM pipeline_versions WHERE agent_id = ?"
        " AND author IN (?, ?) AND created_at >= ?",
        (agent_id, *own_authors(agent_id), since),
    ).fetchone()
    return int(row[0])


def _check_change_limit(conn: sqlite3.Connection, agent_id: str, count: int) -> None:
    """Refuse changes past ``guardrails.max_pipeline_changes_per_day``.

    "Per day" is the last 24 hours (a rolling window), so that the limit
    does not depend on the time zone. A batch of ``count`` changes that
    would pass the limit is refused whole. Raise ``PipelineError``
    (``change_limit``). The caller's transaction then undoes the change.
    """
    from hagent_app.agents.store import find_agent  # noqa: PLC0415 - import cycle

    agent = find_agent(conn, agent_id)
    if agent is None:
        return
    limit = agent.definition.guardrails.max_pipeline_changes_per_day
    since = (datetime.now(UTC) - CHANGE_WINDOW).isoformat()
    made = changes_since(conn, agent_id, since)
    if made + count > limit:
        raise PipelineError(
            "change_limit",
            f"guardrail max_pipeline_changes_per_day: you made {made} pipeline "
            f"changes in the last 24 hours, this request has {count}, and the "
            f"core allows {limit}",
        )


def handler_models(
    conn: sqlite3.Connection, config: PipelineConfig
) -> dict[str, list[tuple[str, str]]]:
    """The own models of the handlers of a configuration, by handler ID.

    A model-call handler names its ``model``; a decision handler can name
    one too. Read from the rule version of each handler.
    """
    found: dict[str, list[tuple[str, str]]] = {}
    for handler in config.handlers:
        row = conn.execute(
            "SELECT spec FROM rule_versions WHERE rule_id = ? AND version = ?",
            (handler.rule_id, handler.version),
        ).fetchone()
        if row is None:
            continue
        action = json.loads(row[0]).get("action") or {}
        model = action.get("model") if isinstance(action, dict) else None
        if isinstance(model, dict) and {"provider", "model"} <= model.keys():
            found[handler.id] = [(str(model["provider"]), str(model["model"]))]
    return found


def check_core(conn: sqlite3.Connection, agent_id: str, config: PipelineConfig) -> None:
    """Refuse a configuration that the current core forbids (``not_allowed``)."""
    from hagent_app.agents.store import find_agent  # noqa: PLC0415 - import cycle

    agent = find_agent(conn, agent_id)
    if agent is None:
        raise PipelineError("agent_not_found", "the agent does not exist")
    errors = config_errors(agent.definition, config, handler_models(conn, config))
    if errors:
        raise PipelineError(
            "not_allowed",
            "the current core forbids this version: " + "; ".join(errors),
        )
