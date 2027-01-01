"""The management routes for settings. ``docs/api.md`` describes them.

No response, error text or change event holds an API key. A key appears
only as a hint (see ``keys.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from aiohttp import web

from hagent_app.common.egress_hosts import STANDARD_HOSTS
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.providers.allowed_models import DEFAULT_ALLOWED_MODELS
from hagent_app.providers.config import PROVIDERS, Provider, ProvidersConfig
from hagent_app.providers.credits import DEFAULT_LOW_CREDIT_THRESHOLD_USD
from hagent_app.providers.spend import DEFAULT_SPEND_DIFFERENCE_USD
from hagent_app.settings.keys import KeyFormatError, check_key, hint
from hagent_app.settings.model import (
    DEFAULT_DATABASE_WARNING_MB,
    DEFAULT_RECORD_RETENTION,
    DEFAULT_STALL_THRESHOLD_MS,
    DEFAULT_TRACE_LIMITS,
    GENERAL_SETTINGS,
    MODEL_LABEL_SUGGESTIONS,
    OPERATOR,
    REMOVED_SETTINGS,
    Actor,
    HistoryEntry,
    SettingsPatchError,
    parse_patch,
    scoped,
    setting_names,
    split_name,
)
from hagent_app.settings.service import SettingsHistoryMovedError
from hagent_app.skills_library import SharedNames, unknown_names

if TYPE_CHECKING:
    from hagent_app.settings.component import SettingsComponent

_BASE = "/api/settings"
# Each provider of ``PROVIDERS`` (TASK-195: also ``anthropic``).
_KEY = _BASE + "/keys/{provider:" + "|".join(PROVIDERS) + "}"
_ENTRY = _BASE + "/history/{entry_id:[0-9]{1,12}}"
_MAX_HISTORY = 200


def history_json(entry: HistoryEntry) -> dict[str, Any]:
    """The JSON form of a history entry. It holds no API key."""
    return {
        "id": entry.id,
        "changed_at": entry.changed_at,
        "actor": {"kind": entry.actor.kind, "id": entry.actor.id},
        "action": entry.action,
        "names": list(entry.names),
        "before": entry.before,
        "after": entry.after,
        "keys_before": entry.keys_before,
        "keys_after": entry.keys_after,
        "restored_from": entry.restored_from,
    }


def _flag(body: dict[str, Any], key: str) -> bool:
    value = body.get(key, False)
    if not isinstance(value, bool):
        raise ApiError(400, "invalid_body", f"{key} must be true or false")
    return value


def settings_view(component: SettingsComponent) -> dict[str, Any]:
    """The settings object of ``GET api/settings``.

    API keys show only the masked hint, never the value. The ``manage``
    tools use the same view. Raise ``RuntimeError`` before start.
    """
    service = component.service()
    keys = component.keys
    base = component.base
    key_info = {}
    for provider in PROVIDERS:
        source, secret = keys.lookup(provider)
        key_info[provider] = {
            "set": bool(secret),
            "hint": hint(secret),
            "source": source,
            "default_source": keys.default_source(provider),
            # TASK-231.8: the time of the last save, only for a key that
            # the settings hold.
            "saved_at": (
                service.key_saved_at(provider) if source == "settings" else None
            ),
        }
    return {
        "keys": key_info,
        "settings": service.stored_values(),
        "defaults": setting_defaults(base),
        "scopes": setting_scopes(),
        # TASK-223: suggested labels, not stored values.
        "model_label_suggestions": {
            key: dict(label) for key, label in MODEL_LABEL_SUGGESTIONS.items()
        },
    }


def setting_scopes() -> list[dict[str, Any]]:
    """The scopes of the settings (TASK-208.4): ``general`` first, then one
    for each registered harness, with the setting names of each, in display
    order. The Settings screen shows one category for each scope."""
    scopes: list[dict[str, Any]] = [
        {"scope": "general", "title": "General", "settings": list(GENERAL_SETTINGS)}
    ]
    scopes.extend(
        {
            "scope": d.kind,
            "title": d.title,
            "settings": [scoped(d.kind, n) for n in d.setting_names()],
        }
        for d in DESCRIPTORS
    )
    return scopes


def _harness_defaults(base: ProvidersConfig) -> dict[str, Any]:
    """The default value of each harness setting, by unscoped name."""
    return {
        "daily_budget_usd": base.installation_daily_budget_usd,
        "agent_daily_budget_usd": base.agent_daily_budget_usd,
        "record_retention": dict(DEFAULT_RECORD_RETENTION),
        "trace_limits": dict(DEFAULT_TRACE_LIMITS),
        "egress_refused_networks": [],
        "egress_standard_hosts": list(STANDARD_HOSTS),
        "allowed_models": list(DEFAULT_ALLOWED_MODELS),
        "library_skills_default": [],
        "default_image": "",
    }


def setting_defaults(base: ProvidersConfig) -> dict[str, Any]:
    """The default value of each setting name (scoped or general)."""
    defaults: dict[str, Any] = {
        "low_credit_threshold_usd": DEFAULT_LOW_CREDIT_THRESHOLD_USD,
        "spend_difference_usd": DEFAULT_SPEND_DIFFERENCE_USD,
        "price_overrides": dict(base.price_overrides),
        "genai_prices_auto_update": base.genai_prices_auto_update,
        "openrouter_anthropic_first_party": base.openrouter_anthropic_first_party,
        "cache_lifetime_overrides": dict(base.cache_lifetime_overrides),
        "pin_notify": {"users": [], "services": []},
        "database_warning_mb": DEFAULT_DATABASE_WARNING_MB,
        "stall_threshold_ms": DEFAULT_STALL_THRESHOLD_MS,
        "true_last_reported": False,
        "model_labels": {},
    }
    harness = _harness_defaults(base)
    for descriptor in DESCRIPTORS:
        for name in descriptor.setting_names():
            value = descriptor.setting_defaults.get(name, harness.get(name))
            if isinstance(value, tuple):
                value = list(value)
            defaults[scoped(descriptor.kind, name)] = value
    return defaults


def check_skill_names(shared: SharedNames | None, changes: Mapping[str, Any]) -> None:
    """Refuse a default set (``library_skills_default``) with a name that is
    no installed skill (TASK-230). Raise ``SettingsPatchError``."""
    details = [
        {
            "loc": [name],
            "msg": f"no installed skill is {unknown!r}",
            "type": "unknown_library_skill",
        }
        for name, value in changes.items()
        if split_name(name)[1] == "library_skills_default" and value
        for unknown in unknown_names(value, shared)
    ]
    if details:
        raise SettingsPatchError(details)


async def apply_settings_change(
    component: SettingsComponent,
    changes: dict[str, Any],
    actor: Actor,
    *,
    expected: Mapping[str, Any] | None = None,
) -> int | None:
    """Store validated settings changes and publish the change event.

    ``PATCH api/settings`` and ``manage.change_settings`` use it.
    ``expected`` is the compare-and-swap of ``SettingsService.update``.
    Return the ID of the history row, or ``None`` for no change. Raise
    ``SettingsPatchError`` when a default set names a skill that the app
    does not have.
    """
    if not changes:
        return None
    check_skill_names(component.shared_skills, changes)
    entry_id = await component.service().update(changes, actor, expected=expected)
    component.publish_change()
    return entry_id


class SettingsApi:
    """The routes of the settings area."""

    def __init__(self, component: SettingsComponent) -> None:
        self._component = component

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(_BASE, self.get_settings),
            web.patch(_BASE, self.patch_settings),
            web.post(_BASE + "/reset", self.reset),
            web.get(_BASE + "/history", self.history),
            web.post(_ENTRY + "/restore", self.restore),
            web.put(_KEY, self.put_key),
            web.delete(_KEY, self.delete_key),
        ]

    def _body(self) -> dict[str, Any]:
        try:
            return settings_view(self._component)
        except RuntimeError as err:
            raise ApiError(503, "not_ready", "the settings are not loaded") from err

    async def get_settings(self, request: web.Request) -> web.Response:
        return json_response(self._body())

    async def patch_settings(self, request: web.Request) -> web.Response:
        self._body()  # 503 before start
        raw = await read_json(request)
        if not isinstance(raw, dict):
            raise ApiError(400, "invalid_body", "the body must be a JSON object")
        try:
            patch = parse_patch(raw, image_origins=self._component.image_origins())
        except SettingsPatchError as err:
            raise ApiError(
                422, "settings_invalid", "the settings are not valid", err.details
            ) from err
        try:
            await apply_settings_change(self._component, patch.changes(), OPERATOR)
        except SettingsPatchError as err:
            raise ApiError(
                422, "settings_invalid", "the settings are not valid", err.details
            ) from err
        return json_response(self._body())

    async def put_key(self, request: web.Request) -> web.Response:
        self._body()
        provider = cast("Provider", request.match_info["provider"])
        raw = await read_json(request)
        if not isinstance(raw, dict) or set(raw) != {"key"}:
            raise ApiError(400, "invalid_body", 'the body must be {"key": "<API key>"}')
        try:
            value = check_key(raw["key"])
        except KeyFormatError as err:
            raise ApiError(422, "invalid_key", str(err)) from None
        await self._component.service().set_key(provider, value, OPERATOR)
        self._component.publish_change()
        return json_response(self._body())

    async def delete_key(self, request: web.Request) -> web.Response:
        self._body()
        provider = cast("Provider", request.match_info["provider"])
        await self._component.service().set_key(provider, None, OPERATOR)
        self._component.publish_change()
        return json_response(self._body())

    async def reset(self, request: web.Request) -> web.Response:
        """POST /api/settings/reset: return settings to their defaults."""
        body = self._body()
        raw = await read_json(request) if request.can_read_body else {}
        if not isinstance(raw, dict) or set(raw) - {"settings", "api_keys", "preview"}:
            raise ApiError(
                400,
                "invalid_body",
                "the body takes only settings, api_keys and preview",
            )
        names = raw.get("settings")
        known = setting_names()
        if isinstance(names, list):
            # An old client can name a removed setting. An empty list resets nothing.
            names = [n for n in names if n not in REMOVED_SETTINGS]
        if names is not None and (
            not isinstance(names, list)
            or not all(isinstance(n, str) and n in known for n in names)
        ):
            raise ApiError(
                400,
                "invalid_body",
                f"settings must be a list of setting names: {list(known)}",
            )
        api_keys = _flag(raw, "api_keys")
        service = self._component.service()
        chosen = list(known) if names is None else list(dict.fromkeys(names))
        if _flag(raw, "preview"):
            stored = body["settings"]
            return json_response(
                {
                    "preview": True,
                    "changes": [
                        {
                            "name": name,
                            "old": stored[name],
                            "new": None,
                            "default": body["defaults"][name],
                        }
                        for name in chosen
                        if stored[name] is not None
                    ],
                    "api_keys": [
                        p for p in PROVIDERS if api_keys and service.key(p) is not None
                    ],
                }
            )
        changed = await service.reset(chosen, api_keys=api_keys, actor=OPERATOR)
        if changed:
            self._component.publish_change()
        return json_response(self._body())

    async def history(self, request: web.Request) -> web.Response:
        """GET /api/settings/history?limit=N&before=ID: newest first."""
        self._body()
        try:
            limit = int(request.query.get("limit", "50"))
            before_text = request.query.get("before")
            before = int(before_text) if before_text is not None else None
        except ValueError as err:
            raise ApiError(
                400, "invalid_query", "limit and before must be integers"
            ) from err
        limit = max(1, min(limit, _MAX_HISTORY))
        entries = await self._component.service().history(limit, before)
        return json_response({"entries": [history_json(e) for e in entries]})

    async def restore(self, request: web.Request) -> web.Response:
        """POST /api/settings/history/{id}/restore with {"to": before|after}
        and {"base_id": the newest entry that the person saw}."""
        self._body()
        raw = await read_json(request) if request.can_read_body else {}
        if not isinstance(raw, dict) or set(raw) - {"to", "base_id"}:
            raise ApiError(400, "invalid_body", 'the body takes "to" and "base_id"')
        base_id = raw.get("base_id")
        if "base_id" in raw and type(base_id) is not int:
            raise ApiError(400, "invalid_body", "base_id must be an integer")
        to = raw.get("to", "after")
        if to not in {"before", "after"}:
            raise ApiError(400, "invalid_body", 'to must be "before" or "after"')
        entry_id = int(request.match_info["entry_id"])
        try:
            changed = await self._component.service().restore(
                entry_id, to=to, actor=OPERATOR, base_id=base_id
            )
        except SettingsHistoryMovedError as err:
            raise ApiError(
                409,
                "settings_conflict",
                "the settings changed",
                {"current_id": err.current_id},
            ) from err
        except KeyError as err:
            raise ApiError(
                404, "history_not_found", f"no settings change {entry_id}"
            ) from err
        if changed:
            self._component.publish_change()
        return json_response(self._body())
