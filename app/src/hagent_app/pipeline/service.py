"""The pipeline service: reads and changes for the API and the tools.

The tools and the management API share it, so that both apply the same
checks. Every change runs in one database transaction with the version that
records it (``pipeline/store.py``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic import ValidationError

from hagent_app.agents.models import Agent
from hagent_app.agents.pipeline import PipelineSettings, settings_errors
from hagent_app.agents.store import find_agent
from hagent_app.pipeline import store
from hagent_app.pipeline.store import PipelineError
from hagent_app.storage import Database, transaction

# The minimum wake-up of an agent (``SchedulerComponent.wake_up``).
type WakeUpSource = Callable[[str], Awaitable[Mapping[str, Any]]]
# The schedules and subscriptions of an agent (``list_public``).
type ItemSource = Callable[[str, str], Awaitable[list[dict[str, Any]]]]
# A listener for each new version: the agent ID and the version number.
type ChangeListener = Callable[[str, int], None]


class PipelineService:
    """Pipeline reads and changes. ``bind`` it to the database before use."""

    def __init__(self) -> None:
        self._db: Database | None = None
        self.wake_up: WakeUpSource | None = None
        self.items: ItemSource | None = None
        self.on_change: ChangeListener | None = None

    def bind(self, db: Database | None) -> None:
        """Set or clear the database."""
        self._db = db

    def _database(self) -> Database:
        if self._db is None:
            raise PipelineError("unavailable", "the pipeline is not available yet")
        return self._db

    async def get(self, agent_id: str) -> dict[str, Any]:
        """The current version with its configuration and the live state.

        ``schedules`` and ``subscriptions`` are the live scheduler items of
        the agent. They are not versioned. ``wake_up`` is the minimum
        wake-up of the core and its next time. ``handlers`` lists the live
        handlers in order with their type (rule, decision or model), name,
        version, state and model.
        """

        def run(conn: Any) -> dict[str, Any]:
            number, config = store.current(conn, agent_id)
            found = store.get_version(conn, agent_id, number) if number else None
            return {
                "agent_id": agent_id,
                "version": number,
                "reason": None if found is None else found["reason"],
                "author": None if found is None else found["author"],
                "created_at": None if found is None else found["created_at"],
                "config": config.to_data(),
                "handlers": store.handler_views(conn, agent_id),
            }

        data = await self._database().run(run)
        if self.items is not None:
            data["schedules"] = await self.items(agent_id, "schedule")
            data["subscriptions"] = await self.items(agent_id, "subscription")
        if self.wake_up is not None:
            data["wake_up"] = dict(await self.wake_up(agent_id))
        return data

    async def history(self, agent_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """The versions, newest first, without their configuration."""
        return await self._database().run(
            lambda c: store.list_versions(c, agent_id, limit=limit)
        )

    async def version(self, agent_id: str, version: int) -> dict[str, Any]:
        """One version with its configuration. Raise ``PipelineError``."""
        found = await self._database().run(
            lambda c: store.get_version(c, agent_id, version)
        )
        if found is None:
            raise PipelineError(
                "unknown_version", f"the pipeline has no version {version}"
            )
        return found

    async def diff(
        self, agent_id: str, from_version: int, to_version: int | None
    ) -> dict[str, Any]:
        """The difference between two versions. ``None`` is the current one."""

        def run(conn: Any) -> dict[str, Any]:
            number, _config = store.current(conn, agent_id)
            target = number if to_version is None else to_version
            old = store.config_of(conn, agent_id, from_version)
            new = store.config_of(conn, agent_id, target)
            if old is None or new is None or max(from_version, target) > number:
                raise PipelineError(
                    "unknown_version",
                    f"the pipeline has versions 0 to {number}",
                )
            return {
                "from": from_version,
                "to": target,
                "diff": store.diff(old, new),
            }

        return await self._database().run(run)

    async def rollback(
        self, agent_id: str, version: int, *, reason: str, author: str
    ) -> dict[str, Any]:
        """Make an older version current again (``store.rollback``).

        The settings of the target version must pass the guardrails of the
        current core: the core can have changed since that version (for
        example a narrower model allowlist). The check reads the core in
        the write transaction. Raise ``PipelineError`` ``not_allowed``.
        """

        def run(conn: Any) -> dict[str, Any]:
            with transaction(conn):
                agent: Agent | None = find_agent(conn, agent_id)
                if agent is None:
                    raise PipelineError("agent_not_found", "the agent does not exist")
                target = store.config_of(conn, agent_id, version)
                if target is not None:
                    errors = settings_errors(agent.definition, target.settings)
                    if errors:
                        raise PipelineError(
                            "not_allowed",
                            f"version {version} has settings that the current "
                            f"core does not allow: {'; '.join(errors)}",
                        )
                return store.rollback(
                    conn, agent_id, version, reason=reason, author=author
                )

        result = await self._database().run(run)
        self._changed(agent_id, result)
        return result

    async def set_settings(
        self,
        agent_id: str,
        changes: Mapping[str, Any],
        *,
        reason: str,
        author: str,
    ) -> dict[str, Any]:
        """Change the settings of the pipeline. Raise ``PipelineError``.

        ``changes`` is a merge patch over the current settings. The new
        settings must pass the guardrails of the current core (the model
        allowlist). The check reads the core in the write transaction.
        """

        def run(conn: Any) -> dict[str, Any]:
            with transaction(conn):
                agent: Agent | None = find_agent(conn, agent_id)
                if agent is None:
                    raise PipelineError("agent_not_found", "the agent does not exist")
                _number, config = store.current(conn, agent_id)
                data = {**config.settings.model_dump(mode="json"), **dict(changes)}
                try:
                    settings = PipelineSettings.model_validate(data, strict=False)
                except ValidationError as err:
                    raise PipelineError(
                        "invalid_settings", _validation_text(err)
                    ) from err
                errors = settings_errors(agent.definition, settings)
                if errors:
                    raise PipelineError("not_allowed", "; ".join(errors))
                number = store.change_settings(
                    conn, agent_id, settings, reason=reason, author=author
                )
                current, _ = store.current(conn, agent_id)
                return {
                    "version": current,
                    "changed": number is not None,
                    "settings": settings.model_dump(mode="json"),
                }

        result = await self._database().run(run)
        self._changed(agent_id, result)
        return result

    def _changed(self, agent_id: str, result: Mapping[str, Any]) -> None:
        if result.get("changed") and self.on_change is not None:
            self.on_change(agent_id, int(result["version"]))


def _validation_text(err: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
        for e in err.errors(include_url=False)
    )
