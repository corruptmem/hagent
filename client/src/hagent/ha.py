"""The ``ha`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

import builtins
from typing import Any

from hagent import _models
from hagent._call import UNSET, Unset, call

__all__ = [
    "admin_change",
    "admin_read",
    "call_service",
    "find_entities",
    "get_history",
    "get_state",
    "get_statistics",
]


def admin_change(
    *,
    command: builtins.dict[str, Any],
) -> Any:
    """Change HA configuration: registry entries, helpers and dashboards. Admin level
    only. The audit log keeps the previous version.
    """
    return call("ha.admin_change", _models.HaAdminChange, locals())


def admin_read(
    *,
    command: builtins.dict[str, Any],
) -> Any:
    """Read HA configuration: registries, helpers, dashboards, automation and script
    configuration. Admin level only.
    """
    return call("ha.admin_read", _models.HaAdminRead, locals())


def call_service(
    *,
    domain: str,
    service: str,
    target: builtins.dict[str, Any] | Unset | None = UNSET,
    data: builtins.dict[str, Any] | Unset | None = UNSET,
    return_response: bool | Unset = UNSET,
) -> Any:
    """Call a Home Assistant service. Name the target entities. The call must stay
    inside your scope and outputs. With read access, you can call only data-only
    services: weather.get_forecasts, calendar.get_events, todo.get_items,
    schedule.get_schedule, and the response-only services that your definition names.
    Set return_response to true and name target entities in your read scope.
    """
    return call("ha.call_service", _models.HaCallService, locals())


def find_entities(
    *,
    query: str | Unset | None = UNSET,
    domain: str | Unset | None = UNSET,
    area_id: str | Unset | None = UNSET,
    limit: int | Unset = UNSET,
) -> Any:
    """Find entities in your scope by words in the entity ID or name, by domain, or by
    area.
    """
    return call("ha.find_entities", _models.HaFindEntities, locals())


def get_history(
    *,
    entity_ids: builtins.list[Any],
    start: str,
    end: str | Unset | None = UNSET,
    output_file: str | Unset | None = UNSET,
) -> Any:
    """Read the state history of up to 50 entities in a time range. Give output_file to
    write the full history to a workspace file (one row for each state) and get only a
    summary.
    """
    return call("ha.get_history", _models.HaGetHistory, locals())


def get_state(
    *,
    entity_id: str | builtins.list[Any],
    attributes: bool | builtins.list[Any] | Unset = UNSET,
    times: bool | Unset = UNSET,
) -> Any:
    """Read the current state, attributes and times of one entity, or of a list of up to
    50 entities in one call. Give a list when you need more than one entity: the result
    is {"states": [...]} in the order of the list. An unknown entity has state null. One
    entity outside your scope refuses the whole call. attributes: true (all, the
    default), false (none) or a list of the attribute keys to keep. times: true (the
    default) or false (no times). A large result (for example a list with all
    attributes) comes back as a summary and a workspace file, not as the full data. For
    a bulk read, set attributes to false or to the keys that you need, and times to
    false when you do not need them. last_changed: the last change of the value.
    last_updated: the last change of the value or an attribute. last_reported: the last
    report, also with the same value. An old last_changed with a recent last_reported
    means a live sensor with a steady value. last_reported can be up to one refresh
    interval late (the states option report_refresh_seconds, 5 minutes by default). In
    shadow mode, an entity that you wrote shows your newest would-be value, with the key
    shadow (its time, the service, and the live HA value).
    """
    return call("ha.get_state", _models.HaGetState, locals())


def get_statistics(
    *,
    statistic_ids: builtins.list[Any],
    start: str,
    end: str | Unset | None = UNSET,
    period: str | Unset = UNSET,
    output_file: str | Unset | None = UNSET,
) -> Any:
    """Read long-term statistics (mean, min, max, sum) of up to 50 entities. Give
    output_file to write the full statistics to a workspace file (one row for each
    period) and get only a summary.
    """
    return call("ha.get_statistics", _models.HaGetStatistics, locals())
