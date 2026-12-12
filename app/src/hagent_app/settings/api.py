"""The management routes for settings. ``docs/api.md`` describes them.

No response, error text or change event holds an API key. A key appears
only as a hint (see ``keys.py``).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, cast

from aiohttp import web

from hagent_app.agents.prompts import DEFAULTS
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.http.users import SUPERVISOR_ADDRESS, USER_HEADER
from hagent_app.providers.allowed_models import DEFAULT_ALLOWED_MODELS, unknown_message
from hagent_app.providers.config import PROVIDERS, Provider, ProvidersConfig
from hagent_app.providers.credits import DEFAULT_LOW_CREDIT_THRESHOLD_USD
from hagent_app.providers.decisions import DEFAULT_DECISION_MODELS
from hagent_app.settings.keys import KeyFormatError, check_key, hint
from hagent_app.settings.model import (
    DEFAULT_CODE_RETENTION,
    DEFAULT_COMMIT_REMINDER_HOURS,
    DEFAULT_DATABASE_WARNING_MB,
    DEFAULT_JOB_MODELS,
    DEFAULT_PIPELINE_RETENTION,
    DEFAULT_REFUSAL_FALLBACK_MODEL,
    DEFAULT_REPO_GIT_WARNING_MB,
    DEFAULT_RULE_BACKTEST_CASES,
    DEFAULT_RULE_BACKTEST_SECONDS,
    DEFAULT_SANDBOX_LIMITS,
    DEFAULT_SANDBOX_MEMORY_GUARD,
    DEFAULT_SANDBOX_MIN_FREE_DISK_MB,
    DEFAULT_STALL_THRESHOLD_MS,
    DEFAULT_TOOL_RESULT_RETENTION_DAYS,
    DEFAULT_TOOL_RESULT_THRESHOLD_CHARS,
    DEFAULT_TRACE_LIMITS,
    DEFAULT_WORKSPACE_MAX_ENTRIES,
    DEFAULT_WORKSPACE_QUOTA_MB,
    GENERAL_SETTINGS,
    MODEL_LABEL_SUGGESTIONS,
    USER_ID,
    Actor,
    HistoryEntry,
    SettingsPatchError,
    parse_patch,
    scoped,
    setting_names,
    split_name,
)
from hagent_app.skills_library import (
    DEFAULT_LIBRARY_SKILLS,
    SharedNames,
    unknown_names,
)

if TYPE_CHECKING:
    from hagent_app.settings.component import SettingsComponent

_BASE = "/api/settings"
# Each provider of ``PROVIDERS`` (TASK-195: also ``anthropic``).
_KEY = _BASE + "/keys/{provider:" + "|".join(PROVIDERS) + "}"
_ENTRY = _BASE + "/history/{entry_id:[0-9]{1,12}}"
_MAX_HISTORY = 200


def request_actor(request: web.Request) -> Actor:
    """The person of a management request.

    The HA user ID comes from the Ingress header, and only when the
    Supervisor sent the request. Otherwise the ID is ``None``.
    """
    user_id = request.headers.get(USER_HEADER, "").strip()
    if request.remote == SUPERVISOR_ADDRESS and USER_ID.fullmatch(user_id):
        return Actor("person", user_id)
    return Actor("person")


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
        "built_in_decision_models": [
            dataclasses.asdict(m) for m in DEFAULT_DECISION_MODELS
        ],
        # TASK-223: suggested labels, from the job model defaults. Not
        # stored values.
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
        "decision_models": [dict(m) for m in base.decision_models],
        "review_prompt": DEFAULTS["review_prompt"],
        "summary_instructions": DEFAULTS["summary_instructions"],
        "workspace_quota_mb": DEFAULT_WORKSPACE_QUOTA_MB,
        "tool_result_threshold_chars": DEFAULT_TOOL_RESULT_THRESHOLD_CHARS,
        "tool_result_retention_days": DEFAULT_TOOL_RESULT_RETENTION_DAYS,
        "workspace_max_entries": DEFAULT_WORKSPACE_MAX_ENTRIES,
        "sandbox_limits": dict(DEFAULT_SANDBOX_LIMITS),
        "sandbox_min_free_disk_mb": DEFAULT_SANDBOX_MIN_FREE_DISK_MB,
        "rule_backtest_cases": DEFAULT_RULE_BACKTEST_CASES,
        "rule_backtest_seconds": DEFAULT_RULE_BACKTEST_SECONDS,
        "repo_git_warning_mb": DEFAULT_REPO_GIT_WARNING_MB,
        "commit_reminder_hours": DEFAULT_COMMIT_REMINDER_HOURS,
        "code_retention": dict(DEFAULT_CODE_RETENTION),
        "pipeline_retention": dict(DEFAULT_PIPELINE_RETENTION),
        "trace_limits": dict(DEFAULT_TRACE_LIMITS),
        "egress_refused_networks": [],
        "refusal_fallback_model": dict(DEFAULT_REFUSAL_FALLBACK_MODEL),
        "job_models": {
            job: dict(value) if isinstance(value, dict) else value
            for job, value in DEFAULT_JOB_MODELS.items()
        },
        "allowed_models": list(DEFAULT_ALLOWED_MODELS),
        "library_skills_default": list(DEFAULT_LIBRARY_SKILLS),
        "default_cache_lifetime": base.default_cache_lifetime,
    }


def setting_defaults(base: ProvidersConfig) -> dict[str, Any]:
    """The default value of each setting name (scoped or general)."""
    defaults: dict[str, Any] = {
        "low_credit_threshold_usd": DEFAULT_LOW_CREDIT_THRESHOLD_USD,
        "price_overrides": dict(base.price_overrides),
        "genai_prices_auto_update": base.genai_prices_auto_update,
        "openrouter_anthropic_first_party": base.openrouter_anthropic_first_party,
        "anthropic_max_output_tokens": base.anthropic_max_output_tokens,
        "compaction_max_output_tokens": base.compaction_max_output_tokens,
        "cache_lifetime_overrides": dict(base.cache_lifetime_overrides),
        "pin_notify": {"users": [], "services": []},
        "database_warning_mb": DEFAULT_DATABASE_WARNING_MB,
        "sandbox_memory_guard": dict(DEFAULT_SANDBOX_MEMORY_GUARD),
        "stall_threshold_ms": DEFAULT_STALL_THRESHOLD_MS,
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


# The harness settings that name a chat model. A save refuses a model that
# the app does not know (TASK-157, ``model_unknown``).
MODEL_SETTINGS = ("refusal_fallback_model",)


class SettingsModelUnknownError(ValueError):
    """A settings change names a model that the app does not know."""

    code = "model_unknown"

    def __init__(self, details: list[dict[str, Any]]) -> None:
        self.details = details
        super().__init__("; ".join(d["msg"] for d in details))


def unknown_model_details(
    known: Callable[[str, str], bool] | None, changes: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The errors (API format) of each model setting of ``changes`` that
    names a model that the app does not know. ``None`` (a reset) and
    ``"off"`` name no model."""
    if known is None:
        return []
    out: list[dict[str, Any]] = []
    named: list[tuple[list[str], Mapping[str, Any]]] = []
    for name, value in changes.items():
        setting = split_name(name)[1]
        if setting in MODEL_SETTINGS and isinstance(value, Mapping):
            named.append(([name], value))
        # TASK-168: a map of job to a model or "chat".
        if setting == "job_models" and isinstance(value, Mapping):
            named.extend(
                ([name, str(job)], entry)
                for job, entry in value.items()
                if isinstance(entry, Mapping)
            )
    for loc, value in named:
        provider, model = str(value["provider"]), str(value["model"])
        if not known(provider, model):
            out.append(
                {
                    "loc": loc,
                    "msg": unknown_message(provider, model),
                    "type": "model_unknown",
                }
            )
    return out


def check_skill_names(shared: SharedNames | None, changes: Mapping[str, Any]) -> None:
    """Refuse a default set (``library_skills_default``) with a name that is
    no library skill and no shared skill (TASK-230). Raise
    ``SettingsPatchError``."""
    details = [
        {
            "loc": [name],
            "msg": f"no skill of the library and no installed skill is {unknown!r}",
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
    ``SettingsModelUnknownError`` when a model setting names a model that
    the app does not know (``SettingsComponent.model_known``), and
    ``SettingsPatchError`` when a default set names a skill that the app
    does not have.
    """
    if not changes:
        return None
    check_skill_names(component.shared_skills, changes)
    details = unknown_model_details(component.model_known, changes)
    if details:
        raise SettingsModelUnknownError(details)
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
            patch = parse_patch(raw)
        except SettingsPatchError as err:
            raise ApiError(
                422, "settings_invalid", "the settings are not valid", err.details
            ) from err
        try:
            await apply_settings_change(
                self._component, patch.changes(), request_actor(request)
            )
        except SettingsPatchError as err:
            raise ApiError(
                422, "settings_invalid", "the settings are not valid", err.details
            ) from err
        except SettingsModelUnknownError as err:
            raise ApiError(422, err.code, str(err), err.details) from err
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
        await self._component.service().set_key(provider, value, request_actor(request))
        self._component.publish_change()
        return json_response(self._body())

    async def delete_key(self, request: web.Request) -> web.Response:
        self._body()
        provider = cast("Provider", request.match_info["provider"])
        await self._component.service().set_key(provider, None, request_actor(request))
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
        changed = await service.reset(
            chosen, api_keys=api_keys, actor=request_actor(request)
        )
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
        """POST /api/settings/history/{id}/restore with {"to": before|after}."""
        self._body()
        raw = await read_json(request) if request.can_read_body else {}
        if not isinstance(raw, dict) or set(raw) - {"to"}:
            raise ApiError(400, "invalid_body", 'the body takes only "to"')
        to = raw.get("to", "after")
        if to not in {"before", "after"}:
            raise ApiError(400, "invalid_body", 'to must be "before" or "after"')
        entry_id = int(request.match_info["entry_id"])
        try:
            changed = await self._component.service().restore(
                entry_id, to=to, actor=request_actor(request)
            )
        except KeyError as err:
            raise ApiError(
                404, "history_not_found", f"no settings change {entry_id}"
            ) from err
        if changed:
            self._component.publish_change()
        return json_response(self._body())
