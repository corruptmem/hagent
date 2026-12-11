"""The HA catalogue for the pickers of the management UI.

The catalogue joins the state cache with the HA registries. It sends only
the fixed read commands in ``REGISTRY_COMMANDS`` to HA. No request value
reaches HA, so the endpoint cannot change HA.

The management UI uses this endpoint, and HA has authenticated the user
before Ingress forwards the request. The ``manage.ha_catalog`` tool reads
the same data through ``catalog()``, for an agent that has the ``manage``
tool group (task-31). The tool executor checks that group first. Other
agent tools read HA only through the scope check of the ``ha`` group.

The component keeps the registry data for ``REGISTRY_TTL`` seconds. When HA
is offline, it returns the last data that it has, with ``stale`` set.

``api/ha/users`` lists the HA users for the user picker of the pin notices (task-20,
TASK-159). It
sends only the fixed read command ``USERS_COMMAND``, which needs an HA
administrator token. If HA refuses it or is offline, the route uses the
``person`` entities of the state cache, which carry a ``user_id``
attribute. It never fails because of HA: with no source, it returns an
empty list and the reason. ``person`` tells if a ``person`` entity links
the user: the pin notices reach a user only through that entity.

``api/ha/notify-services`` lists the notify services for the same picker
(TASK-231.4). It reads the services of the registry data.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.ha.client import HAError
from hagent_app.http.errors import ApiError, json_response

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

REGISTRY_TTL = 30.0
REGISTRY_COMMANDS: Mapping[str, str] = {
    "entities": "config/entity_registry/list",
    "devices": "config/device_registry/list",
    "areas": "config/area_registry/list",
    "floors": "config/floor_registry/list",
    "labels": "config/label_registry/list",
    "services": "get_services",
}
CATALOG_PATH = "/api/ha/catalog"
USERS_PATH = "/api/ha/users"
NOTIFY_SERVICES_PATH = "/api/ha/notify-services"
# ``notify.send_message`` sends to notify entities. It needs an entity ID,
# so a pin notice cannot use it as a target.
NOTIFY_ENTITY_SERVICE = "send_message"
USERS_COMMAND = "config/auth/list"


class CatalogUnavailableError(RuntimeError):
    """The catalog component has not started."""


@dataclass
class _Registries:
    data: dict[str, Any] = field(default_factory=dict)
    loaded_at: float | None = None
    complete: bool = False


class CatalogComponent:
    """The ``api/ha/catalog`` route."""

    name = "ha_catalog"

    def __init__(self) -> None:
        self._ctx: AppContext | None = None
        self._registries = _Registries()
        self._lock = asyncio.Lock()

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return [
            web.get(CATALOG_PATH, self._catalog),
            web.get(USERS_PATH, self._users),
            web.get(NOTIFY_SERVICES_PATH, self._notify_services),
        ]

    async def start(self, ctx: AppContext) -> None:
        """Bind to the HA client and the state cache."""
        self._ctx = ctx

    async def stop(self) -> None:
        """Release the context."""
        self._ctx = None

    async def catalog(self) -> dict[str, Any]:
        """The catalogue with its ``stale`` flag. Raise before start."""
        ctx = self._ctx
        if ctx is None:
            msg = "the catalog component is not running"
            raise CatalogUnavailableError(msg)
        registries = await self._load(ctx)
        body = build_catalog(ctx, registries.data)
        body["stale"] = ctx.states.stale or not registries.complete
        return body

    async def _catalog(self, _request: web.Request) -> web.Response:
        try:
            body = await self.catalog()
        except CatalogUnavailableError as err:
            raise ApiError(503, "not_ready", str(err)) from err
        return json_response(body)

    async def _users(self, _request: web.Request) -> web.Response:
        ctx = self._ctx
        if ctx is None:
            raise ApiError(503, "not_ready", "the catalog component is not running")
        reason = "HA is not connected"
        if ctx.ha.connected:
            try:
                raw = await ctx.ha.command({"type": USERS_COMMAND})
            except (HAError, TimeoutError) as err:
                _LOG.warning("HA command %s failed: %s", USERS_COMMAND, err)
                reason = f"HA refused {USERS_COMMAND}"
            else:
                linked = {user["id"] for user in person_users(ctx)}
                users = [
                    {**user, "person": user["id"] in linked} for user in auth_users(raw)
                ]
                return json_response({"source": "auth", "reason": None, "users": users})
        users = person_users(ctx)
        return json_response(
            {"source": "persons" if users else None, "reason": reason, "users": users}
        )

    async def _notify_services(self, _request: web.Request) -> web.Response:
        ctx = self._ctx
        if ctx is None:
            raise ApiError(503, "not_ready", "the catalog component is not running")
        registries = await self._load(ctx)
        services = notify_services(registries.data.get("services"))
        return json_response({"stale": not registries.complete, "services": services})

    async def _load(self, ctx: AppContext) -> _Registries:
        async with self._lock:
            current = self._registries
            fresh = (
                current.complete
                and current.loaded_at is not None
                and time.monotonic() - current.loaded_at < REGISTRY_TTL
            )
            if fresh or not ctx.ha.connected:
                return current
            data: dict[str, Any] = {}
            complete = True
            for key, command in REGISTRY_COMMANDS.items():
                try:
                    data[key] = await ctx.ha.command({"type": command})
                except (HAError, TimeoutError) as err:
                    _LOG.warning("HA command %s failed: %s", command, err)
                    data[key] = current.data.get(key)
                    complete = False
            self._registries = _Registries(data, time.monotonic(), complete)
            return self._registries


def auth_users(raw: Any) -> list[dict[str, Any]]:
    """Active people from ``config/auth/list``. Drop system users.

    Only the ID, the name, the user name and the administrator flag leave
    the app. Credentials and groups stay out.
    """
    users = []
    for user in _items(raw):
        user_id = user.get("id")
        if (
            not isinstance(user_id, str)
            or user.get("system_generated")
            or user.get("is_active") is False
        ):
            continue
        username = user.get("username")
        users.append(
            {
                "id": user_id,
                "name": str(user.get("name") or username or user_id),
                "username": username if isinstance(username, str) else None,
                "is_admin": bool(user.get("is_admin"))
                if "is_admin" in user
                else "system-admin" in (user.get("group_ids") or []),
            }
        )
    return sorted(users, key=lambda u: (u["name"].lower(), u["id"]))


def person_users(ctx: AppContext) -> list[dict[str, Any]]:
    """Users linked to ``person`` entities in the state cache."""
    users: dict[str, dict[str, Any]] = {}
    for state in ctx.states:
        if not state.entity_id.startswith("person."):
            continue
        user_id = state.attributes.get("user_id")
        if not isinstance(user_id, str) or not user_id:
            continue
        name = state.attributes.get("friendly_name") or state.entity_id
        users[user_id] = {
            "id": user_id,
            "name": str(name),
            "username": None,
            "is_admin": None,
            "person": True,
        }
    return sorted(users.values(), key=lambda u: (u["name"].lower(), u["id"]))


def notify_services(services: Any) -> list[str]:
    """The notify services that a pin notice can use, from ``get_services``."""
    notify = services.get("notify") if isinstance(services, Mapping) else None
    names = notify if isinstance(notify, Mapping) else {}
    return sorted(f"notify.{name}" for name in names if name != NOTIFY_ENTITY_SERVICE)


def _items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def build_catalog(ctx: AppContext, registries: Mapping[str, Any]) -> dict[str, Any]:
    """Join the state cache with the registry data."""
    devices = {
        str(d["id"]): {
            "id": str(d["id"]),
            "name": d.get("name_by_user") or d.get("name") or str(d["id"]),
            "area_id": d.get("area_id"),
            "labels": sorted(d.get("labels") or []),
        }
        for d in _items(registries.get("devices"))
        if d.get("id")
    }
    registry_entities = {
        str(e["entity_id"]): e
        for e in _items(registries.get("entities"))
        if e.get("entity_id")
    }
    entities: dict[str, dict[str, Any]] = {}
    for state in ctx.states:
        entities[state.entity_id] = _entity(
            state.entity_id,
            registry_entities.get(state.entity_id, {}),
            devices,
            state=state.state,
            friendly_name=state.attributes.get("friendly_name"),
        )
    for entity_id, entry in registry_entities.items():
        if entity_id not in entities:
            entities[entity_id] = _entity(entity_id, entry, devices)

    services = registries.get("services")
    service_names = sorted(
        f"{domain}.{service}"
        for domain, items in (services.items() if isinstance(services, dict) else ())
        if isinstance(items, dict)
        for service in items
    )
    return {
        "entities": sorted(entities.values(), key=lambda e: e["entity_id"]),
        "devices": sorted(devices.values(), key=lambda d: (d["name"], d["id"])),
        "areas": sorted(
            (
                {
                    "id": str(a["area_id"]),
                    "name": a.get("name") or str(a["area_id"]),
                    "floor_id": a.get("floor_id"),
                    # A label target also holds the entities of an area
                    # with the label (TASK-210.28).
                    "labels": sorted(a.get("labels") or []),
                }
                for a in _items(registries.get("areas"))
                if a.get("area_id")
            ),
            key=lambda a: str(a["name"]),
        ),
        "floors": sorted(
            (
                {"id": str(f["floor_id"]), "name": f.get("name") or str(f["floor_id"])}
                for f in _items(registries.get("floors"))
                if f.get("floor_id")
            ),
            key=lambda f: f["name"],
        ),
        "labels": sorted(
            (
                {"id": str(lb["label_id"]), "name": lb.get("name") or lb["label_id"]}
                for lb in _items(registries.get("labels"))
                if lb.get("label_id")
            ),
            key=lambda lb: lb["name"],
        ),
        "domains": sorted({e.split(".", 1)[0] for e in entities}),
        "services": service_names,
    }


def _entity(
    entity_id: str,
    entry: Mapping[str, Any],
    devices: Mapping[str, Mapping[str, Any]],
    *,
    state: str | None = None,
    friendly_name: Any = None,
) -> dict[str, Any]:
    device_id = entry.get("device_id")
    device = devices.get(str(device_id)) if device_id else None
    name = entry.get("name") or friendly_name or entry.get("original_name")
    return {
        "entity_id": entity_id,
        "name": str(name) if name else entity_id,
        "domain": entity_id.split(".", 1)[0],
        "state": state,
        "device_id": device_id,
        "area_id": entry.get("area_id") or (device or {}).get("area_id"),
        "labels": sorted(entry.get("labels") or []),
        "disabled": bool(entry.get("disabled_by")),
    }
