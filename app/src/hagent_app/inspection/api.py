"""The inspect routes of the management API (``docs/api.md``, "Inspect").

Every route is read-only. A route keyed by agent filters each statement by
the agent ID.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import web

from hagent_app import json_text
from hagent_app.agui_runs import store as agui_runs
from hagent_app.code import retention, turn_rows
from hagent_app.code.precompaction import RUN_SUFFIX
from hagent_app.http.errors import ApiError, json_response
from hagent_app.inspection import queries
from hagent_app.providers.meter import local_now
from hagent_app.scheduler.redact import redact_text
from hagent_app.tools.executor import HA_CHANGE_TOOLS
from hagent_app.tools.output_tools import OUTPUT_TOOLS
from hagent_app.tools.scope import READ_ALLOWLIST

if TYPE_CHECKING:
    from hagent_app.inspection.component import InspectComponent

_ID = "{agent_id:[a-f0-9]{32}}"
# An invocation ID: 32 hex characters, a conversation turn
# (``code-<agent ID>-<turn ID>``, TASK-71) or a cache expiry compaction run
# (``code-<agent ID>-<turn ID>-cache``, TASK-99). aiohttp puts the pattern
# in a named group, so the alternation applies to the whole ID.
_INVOCATION = (
    "{invocation_id:[a-f0-9]{32}|" + turn_rows.ID_PATTERN + f"(?:{RUN_SUFFIX})?" + "}"
)
_BASE = "/api/inspect"

INVOCATION_STATUSES = frozenset(
    {"queued", "running", "ok", "fallback", "error", "cancelled", "coalesced"}
)
PATHS = frozenset({"rule", "agent_turn", "fallback", "code"})
DECISIONS = frozenset({"allowed", "denied"})
VIEWS = frozenset({"all", "changes", "actions"})
# The "Other HA actions" list of the Outputs tab (TASK-111): the changes to
# HA without the value writes of outputs, which the tab shows per output.
HA_ACTION_TOOLS: frozenset[str] = HA_CHANGE_TOOLS - {t.name for t in OUTPUT_TOOLS}
# The rule of an HA action (TASK-125, ``queries.HaActions``).
HA_ACTIONS = queries.HaActions(HA_ACTION_TOOLS, READ_ALLOWLIST)
MAX_LIMIT = 500
MAX_DAYS = 366
MAX_TEXT = 200
BUCKETS = frozenset({"hour", "day"})
# The longest range of a summary, by bucket size.
MAX_SUMMARY_SPAN = {"hour": timedelta(days=31), "day": timedelta(days=366)}
DEFAULT_SUMMARY_SPAN = {"hour": timedelta(hours=24), "day": timedelta(days=30)}
PREVIEW_CHARS = 160
# More than the longest approval action ID or tag (48 characters).
_SECRET_ID_CHARS = 64
# The times that a query can name. Python dates end at the year 9999.
MIN_YEAR = 1970
MAX_YEAR = 9000


REDACTED = "[redacted]"


def redact_secrets_text(text: str, secrets: list[str]) -> str:
    """JSON text with each secret value replaced by ``REDACTED``."""
    for secret in secrets:
        if secret:
            text = text.replace(json.dumps(secret)[1:-1], REDACTED)
    return text


def cost_since(days: int) -> str:
    """The first local day of a cost report of ``days`` days."""
    return (local_now().date() - timedelta(days=days - 1)).isoformat()


def local_zone() -> tzinfo:
    """The local time zone of the app.

    ``TZ`` names it when it is set, so that the buckets follow the clock
    changes. Else the current offset of the system clock applies, as for
    ``local_now``.
    """
    name = os.environ.get("TZ", "").lstrip(":")
    if name:
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError, ValueError:
            pass
    zone = local_now().tzinfo
    return zone if zone is not None else UTC


def preview_line(text: str | None, secrets: list[str]) -> str | None:
    """The first line of a result or an error, at most ``PREVIEW_CHARS``.

    ``text`` is the head of the value: at most ``queries.HEAD_CHARS``
    characters. The function replaces each whole secret and each approval
    action ID first. A head at the limit can end with a part of a secret
    that no replacement finds, so the function then drops the last
    characters of such a head: as many as the longest secret can have.
    Only then does it take the first line and cut it.
    """
    if text is None:
        return None
    cut = len(text) >= queries.HEAD_CHARS
    margin = max(
        [_SECRET_ID_CHARS, *(len(json.dumps(s)) for s in secrets if s)],
    )
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
            text = text.replace(json.dumps(secret)[1:-1], REDACTED)
    text = redact_text(text)
    if cut:
        text = text[: max(0, len(text) - margin)]
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    if not line:
        return None
    if len(line) > PREVIEW_CHARS:
        line = line[: PREVIEW_CHARS - 1] + "…"
    return line


def _time(request: web.Request, name: str) -> datetime | None:
    """An ISO time with a time zone, or ``None`` when the query has none."""
    value = request.query.get(name)
    if value is None or value == "":
        return None
    try:
        parsed = None if len(value) > MAX_TEXT else datetime.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise ApiError(
            400, "invalid_query", f"{name} must be an ISO time with a time zone"
        )
    if not MIN_YEAR <= parsed.year <= MAX_YEAR:
        raise ApiError(
            400, "invalid_query", f"{name} must be in {MIN_YEAR} to {MAX_YEAR}"
        )
    return parsed


def _utc_text(value: datetime | None) -> str | None:
    """The time in the form of the stored ``created_at`` (UTC)."""
    return None if value is None else value.astimezone(UTC).isoformat()


def _cursor(request: web.Request) -> str | None:
    """``before`` of the invocation list.

    A time with a time zone becomes UTC text, so that it compares with the
    stored ``created_at``. Other text stays as it is (the ``created_at`` of
    an item).
    """
    value = _text(request, "before")
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return value if parsed.tzinfo is None else _utc_text(parsed)
    except ValueError, OverflowError:
        return value


def _limit(request: web.Request, default: int = 100) -> int:
    text = request.query.get("limit", str(default))
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 1 <= value <= MAX_LIMIT:
        raise ApiError(400, "invalid_query", f"limit must be 1 to {MAX_LIMIT}")
    return value


def _choice(request: web.Request, name: str, allowed: frozenset[str]) -> str | None:
    value = request.query.get(name)
    if value is not None and value not in allowed:
        raise ApiError(400, "invalid_query", f"unknown {name} {value!r}")
    return value


def _text(request: web.Request, name: str) -> str | None:
    value = request.query.get(name)
    if value is None or value == "":
        return None
    if len(value) > MAX_TEXT:
        raise ApiError(400, "invalid_query", f"{name} is too long")
    return value


def _agent_id(request: web.Request) -> str | None:
    value = request.query.get("agent_id")
    if value is not None and (
        len(value) != 32 or any(c not in "0123456789abcdef" for c in value)  # noqa: PLR2004
    ):
        raise ApiError(400, "invalid_query", "agent_id must be 32 hex characters")
    return value


def _flag(request: web.Request, name: str) -> bool:
    value = request.query.get(name, "false")
    if value not in {"true", "false"}:
        raise ApiError(400, "invalid_query", f"{name} must be true or false")
    return value == "true"


class InspectApi:
    """The routes of the inspect area."""

    def __init__(self, component: InspectComponent) -> None:
        self._component = component

    def routes(self) -> list[web.RouteDef]:
        """The route table."""
        return [
            web.get(f"{_BASE}/invocations", self.invocations),
            web.get(f"{_BASE}/invocations/summary", self.summary),
            web.get(f"{_BASE}/invocations/{_INVOCATION}", self.trace),
            web.get(
                f"{_BASE}/agui-runs/{{run_id:[A-Za-z0-9_.:-]{{1,128}}}}", self.agui_run
            ),
            web.get(f"{_BASE}/audit", self.audit),
            web.get(f"{_BASE}/triggers", self.triggers),
            web.get(f"{_BASE}/cost", self.cost),
            web.get(f"{_BASE}/agents/{_ID}/permissions", self.permissions),
        ]

    async def _run(self, fn: Any) -> Any:
        return await self._component.db().run(fn)

    def _json(self, data: Any) -> web.Response:
        """A JSON response with each secret value replaced."""
        text = json_text.dumps(data, ensure_ascii=False)
        text = redact_secrets_text(text, self._component.secrets())
        return json_response(text=text)

    async def invocations(self, request: web.Request) -> web.Response:
        """The invocation list, with filters and the history search."""
        filters = queries.InvocationFilter(
            agent_id=_agent_id(request),
            source=_text(request, "source"),
            path=_choice(request, "path", PATHS),
            status=_choice(request, "status", INVOCATION_STATUSES),
            query=_text(request, "q"),
            before=_cursor(request),
            since=_utc_text(_time(request, "since")),
            dry_run=_flag(request, "dry_run"),
            limit=_limit(request),
            heads=True,
        )

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return queries.list_invocations(conn, filters)

        # The time of the app before the query. The UI asks for newer
        # invocations from it, so the clock of the browser never counts.
        now = datetime.now(UTC).isoformat()
        items = await self._run(run)
        secrets = self._component.secrets()
        for item in items:
            result_head = item.pop("result_head")
            error_head = item.pop("error_head")
            item["result_preview"] = preview_line(
                result_head if result_head is not None else error_head, secrets
            )
        return self._json({"invocations": items, "now": now})

    async def summary(self, request: web.Request) -> web.Response:
        """Invocation counts, cost and tokens by hour or day."""
        bucket = _choice(request, "bucket", BUCKETS) or "hour"
        until = _time(request, "until") or datetime.now(UTC)
        since = _time(request, "since") or until - DEFAULT_SUMMARY_SPAN[bucket]
        if since >= until:
            raise ApiError(400, "invalid_query", "since must be before until")
        if until - since > MAX_SUMMARY_SPAN[bucket]:
            days = MAX_SUMMARY_SPAN[bucket].days
            raise ApiError(
                400,
                "invalid_query",
                f"the range of {bucket} buckets is at most {days} days",
            )
        span = queries.SummaryRange(
            since=since,
            until=until,
            bucket=bucket,
            tz=self._component.time_zone(),
            agent_id=_agent_id(request),
            dry_run=_flag(request, "dry_run"),
        )

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            return queries.invocation_summary(conn, span)

        return self._json(await self._run(run))

    async def trace(self, request: web.Request) -> web.Response:
        """The full trace of one invocation."""
        invocation_id = request.match_info["invocation_id"]

        def run(
            conn: sqlite3.Connection,
        ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
            # A turn that the retention rule deleted (TASK-66.16). The check
            # comes first: the provider calls of the turn stay, and the
            # fallback of invocation_trace would show a part of the turn.
            pruned = retention.pruned_turn(conn, invocation_id)
            if pruned is not None:
                return None, pruned
            return queries.invocation_trace(conn, invocation_id), None

        found, pruned = await self._run(run)
        if pruned is not None:
            raise ApiError(
                410,
                "invocation_pruned",
                "the retention rule deleted this conversation turn",
                pruned,
            )
        if found is None:
            raise ApiError(404, "invocation_not_found", "no invocation with this ID")
        return self._json(found)

    async def agui_run(self, request: web.Request) -> web.Response:
        """One AG-UI run with its input, its result and its raw events
        (TASK-210.5). A run that the agent started has no invocation."""
        run_id = request.match_info["run_id"]
        found = await self._run(lambda c: agui_runs.run_trace(c, run_id))
        if found is None:
            raise ApiError(404, "run_not_found", "no AG-UI run with this ID")
        return self._json(found)

    async def audit(self, request: web.Request) -> web.Response:
        """The audit log, newest first.

        ``view=changes`` is the "Changes to HA" view: it leaves out the
        permitted calls that do not change HA, for example ``manage`` reads.
        ``view=actions`` lists only the HA actions (``queries.HaActions``):
        calls that changed HA or would change it, without the value writes
        of outputs. ``decision`` splits them into the permitted and the
        refused ones.
        """
        before = request.query.get("before")
        if before is not None and not before.isdigit():
            raise ApiError(400, "invalid_query", "before must be an audit row ID")
        view = _choice(request, "view", VIEWS)
        filters = queries.AuditFilter(
            agent_id=_agent_id(request),
            decision=_choice(request, "decision", DECISIONS),
            tool=_text(request, "tool"),
            before=None if before is None else int(before),
            limit=_limit(request),
            change_tools=HA_CHANGE_TOOLS if view == "changes" else None,
            ha_actions=HA_ACTIONS if view == "actions" else None,
        )

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return queries.list_audit(conn, filters)

        return self._json({"entries": await self._run(run)})

    async def triggers(self, request: web.Request) -> web.Response:
        """The triggers, with their last runs and events and their next due
        times (TASK-160)."""
        agent_id = _agent_id(request)

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            return queries.triggers(conn, agent_id)

        data = await self._run(run)
        source = self._component.next_due
        due = {} if source is None else await source(agent_id)
        for item in data["items"]:
            item["next_due_at"] = due.get(item["id"])
        return self._json(data)

    async def cost(self, request: web.Request) -> web.Response:
        """Cost totals by agent, day, path and call type."""
        text = request.query.get("days", "30")
        days = int(text) if text.isdigit() else 0
        if not 1 <= days <= MAX_DAYS:
            raise ApiError(400, "invalid_query", f"days must be 1 to {MAX_DAYS}")
        agent_id = _agent_id(request)
        since = cost_since(days)

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            return queries.cost(conn, since, agent_id)

        return self._json(await self._run(run))

    async def permissions(self, request: web.Request) -> web.Response:
        """The effective scopes of one agent and its denied calls."""
        agent = await self._component.agent(request.match_info["agent_id"])
        limit = _limit(request)
        view = self._component.permissions(agent)

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return queries.denied_calls(conn, agent.id, limit)

        view["denied"] = await self._run(run)
        return self._json(view)
