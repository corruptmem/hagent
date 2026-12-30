"""The channel routes of the managed outputs (design-machine section 5.3).

A **managed output** is an HA entity that the agent defines (ADR
2026-11-26, design section 11). A **managed device** is an HA device that
groups such outputs (TASK-137). The routes use ``OutputsComponent``, the
store that the tool ``output.set`` uses too. The rules:

- own outputs only: the agent ID comes from the socket (section 3.1),
  never from the path or the body. A key of another agent is an unknown
  key, so a call cannot reach the output of another agent;
- at most ``guardrails.max_outputs`` outputs and inputs, and 50 devices;
- at most ``guardrails.max_output_changes`` value changes in 60 s (a
  confirmation does not count);
- the 1 MiB bound of the outputs list in the link;
- a device that an output or an input names cannot go (``device_in_use``).

A value write answers with ``context_id``: the HA context ID of the state
change that the write causes. The runner of a repository adds it to its own
writes, so that its event triggers mark the change as ``own``.
``POST /outputs/values`` writes the values of many outputs in one
transaction: one bad value or ``rate_limited`` stores nothing, as for
the tool ``output.set``.

``PUT`` makes or changes an output or a device. The path holds the key.
The body holds the other fields of the spec. ``key`` and ``platform``
cannot change. The link sends each change to HA: the component publishes
the change event ``outputs``, and the link sends the agent snapshot again.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from aiohttp import web
from pydantic import ValidationError

from hagent_app.entities.fields import shown
from hagent_app.http.errors import json_response
from hagent_app.link.protocol import old_warning
from hagent_app.machine.bodies import Bodies, BodyError, read_body, read_json
from hagent_app.outputs.images import MAX_IMAGE_BYTES
from hagent_app.outputs.spec import KEY_PATTERN, DeviceSpec, parse_spec
from hagent_app.outputs.store import new_context_id, unique_id
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.machine.directory import Directory
    from hagent_app.outputs.component import OutputsComponent
    from hagent_app.outputs.spec import OutputBase
    from hagent_app.outputs.store import DeviceRow, OutputRow

_KEY = re.compile(KEY_PATTERN)
# The wait after ``rate_limited`` when the store gives none: the window of
# the value bound.
RETRY_SECONDS = 60.0
# What goes with a value in ``POST /outputs/<key>/value`` (TASK-272).
_STATE_FIELDS = ("available", "last_reset")
_VALUE_FIELDS = {"value", "attributes", *_STATE_FIELDS}

# The channel code (section 4.2) of each code of the output store. Section
# 5.3 keeps the codes of the output tools. ``limit_reached``
# (``guardrails.max_outputs``, 50 devices) and ``not_allowed`` (the outputs
# allowlist of the guardrails) are ``bad_request``: the message names the
# limit.
CODES: Mapping[str, str] = {
    "unknown_output": "not_found",
    "unknown_input": "not_found",
    "unknown_item": "not_found",
    "conflict": "conflict",
    "unit_changed": "conflict",
    "too_large": "too_large",
    "ha_unavailable": "ha_unavailable",
    "delivery_unknown": "delivery_unknown",
    "entity_disabled": "entity_disabled",
    "not_ready": "not_ready",
    "invalid_event": "bad_request",
    "not_owner": "not_found",
    "agent_not_found": "not_found",
    "invalid_value": "bad_request",
    "invalid_spec": "bad_request",
    "fixed_field": "bad_request",
    "unknown_device": "bad_request",
    "key_in_use": "bad_request",
    "sub_agent": "bad_request",
    "parallel_agent": "bad_request",
    "limit_reached": "bad_request",
    "not_allowed": "bad_request",
    "rate_limited": "rate_limited",
    "outputs_too_large": "outputs_too_large",
    # The disk of the app did not take an image.
    "storage_failed": "upstream_error",
    "device_in_use": "device_in_use",
}


class RefusedError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def checked_key(request: web.Request) -> str:
    key = request.match_info["key"]
    if not _KEY.fullmatch(key):
        msg = f"{key!r} is not a key: a-z, 0-9 and _, a letter first, at most 48"
        raise RefusedError("bad_request", msg)
    return key


def _spec(
    parse: Callable[[dict[str, Any]], OutputBase | DeviceSpec], key: str, body: Any
) -> dict[str, Any]:
    """The checked spec of a ``PUT`` body, in the form that the store keeps.
    The store compares this form, so a ``PUT`` with the same body changes
    nothing."""
    if not isinstance(body, dict):
        raise RefusedError("bad_request", "the body is a JSON object")
    if body.get("key", key) != key:
        raise RefusedError(
            "bad_request", "the key of the body is not the key of the path"
        )
    try:
        return parse({**body, "key": key}).to_data()
    except ValidationError as err:
        raise spec_problem(err) from None


def spec_problem(err: ValidationError) -> RefusedError:
    """The refusal of a spec that fails its model."""
    parts = [
        f"{'.'.join(str(p) for p in e['loc']) or 'spec'}: {e['msg']}"
        for e in err.errors(include_url=False, include_context=False)[:5]
    ]
    return RefusedError("bad_request", "; ".join(shown(p) for p in parts))


def wrapped(
    handler: Callable[[web.Request], Any], error: Callable[..., web.Response]
) -> Callable[[web.Request], Any]:
    """``handler`` with the channel error of each refusal."""

    async def run(request: web.Request) -> web.StreamResponse:
        try:
            response: web.StreamResponse = await handler(request)
        except RefusedError as err:
            return error(err.code, err.message)
        except StoreError as err:
            code = CODES.get(err.code, "upstream_error")
            retry = _retry(err) if code == "rate_limited" else None
            return error(code, err.message, retry_after=retry)
        return response

    return run


def _retry(err: StoreError) -> float:
    """The wait in whole seconds (at least 1) after ``rate_limited``."""
    if err.retry_after is None or err.retry_after <= 0:
        return RETRY_SECONDS
    return float(max(1, math.ceil(err.retry_after)))


def with_warning(
    kind: str, item: dict[str, Any], revision: int | None
) -> dict[str, Any]:
    """The answer of a ``PUT``. With an integration that is too old for the
    entity, it has the field ``warning`` (TASK-272)."""
    warning = None if revision is None else old_warning(kind, item, revision)
    return item if warning is None else {**item, "warning": warning}


def own_names(directory: Directory | None, unique: str) -> dict[str, str | None]:
    """The entity ID and the friendly name that HA uses now for an own output or
    input (TASK-289), or ``None`` when HA does not have it yet."""
    if directory is None:
        return {"entity_id": None, "friendly_name": None}
    return directory.own_names(unique)


def names_can_be_old(directory: Directory | None) -> bool:
    """True when the app cannot know if ``own_names`` is right now."""
    return directory is None or directory.warning() is not None


def _attributes(value: Any) -> dict[str, Any] | None:
    if value is not None and not isinstance(value, dict):
        raise RefusedError("bad_request", "attributes is a JSON object")
    return value


class OutputRoutes:
    """``/outputs...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        outputs: OutputsComponent,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
        bodies: Bodies,
        directory: Directory | None = None,
    ) -> None:
        self._outputs = outputs
        self._directory = directory
        self._bodies = bodies
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        # The device routes come first: ``devices`` is also a good key.
        app.router.add_get("/outputs", self._wrap(self._list))
        app.router.add_put("/outputs/devices/{key}", self._wrap(self._put_device))
        app.router.add_delete("/outputs/devices/{key}", self._wrap(self._delete_device))
        app.router.add_post("/outputs/values", self._wrap(self._values))
        app.router.add_put("/outputs/{key}", self._wrap(self._put))
        app.router.add_delete("/outputs/{key}", self._wrap(self._delete))
        app.router.add_post("/outputs/{key}/value", self._wrap(self._value))
        app.router.add_put("/outputs/{key}/image", self._wrap(self._image))

    def _wrap(
        self, handler: Callable[[web.Request], Any]
    ) -> Callable[[web.Request], Any]:
        return wrapped(handler, self._error)

    # ------------------------------------------------------------ outputs

    async def _list(self, request: web.Request) -> web.Response:
        agent_id = self._agent_of(request)
        rows = await self._outputs.link_outputs(agent_id)
        devices = await self._outputs.link_devices(agent_id)
        outputs = [
            row | own_names(self._directory, unique_id(agent_id, row["key"]))
            for row in rows
        ]
        return json_response(
            {
                "outputs": outputs,
                "devices": devices,
                "names_can_be_old": names_can_be_old(self._directory),
            }
        )

    async def _row(self, agent_id: str, key: str) -> OutputRow:
        row = (await self._outputs.specs(agent_id)).get(key)
        if row is None:
            raise RefusedError("not_found", f"you have no output {key!r}")
        return row

    async def _put(self, request: web.Request) -> web.Response:
        agent_id = self._agent_of(request)
        key = checked_key(request)
        spec = _spec(parse_spec, key, await read_json(request))
        status = 200
        current = (await self._outputs.specs(agent_id)).get(key)
        if current is None:
            try:
                await self._outputs.create(agent_id, "output", spec)
                status = 201
            except StoreError as err:
                # A parallel PUT made it first: change it instead.
                if err.code != "key_in_use":
                    raise
                current = await self._row(agent_id, key)
        if current is not None:
            await self._outputs.update(agent_id, "output", current.id, spec)
        row = await self._row(agent_id, key)
        revision = self._outputs.integration_revision()
        return json_response(
            with_warning("outputs", row.link(), revision), status=status
        )

    async def _delete(self, request: web.Request) -> web.Response:
        agent_id = self._agent_of(request)
        row = await self._row(agent_id, checked_key(request))
        await self._outputs.delete(agent_id, "output", row.id)
        return web.Response(status=204)

    async def _value(self, request: web.Request) -> web.Response:
        agent_id = self._agent_of(request)
        key = checked_key(request)
        body = await read_json(request)
        row = (await self._outputs.specs(agent_id)).get(key)
        platform = None if row is None else row.spec["platform"]
        # These keep their value, so the agent also needs a way back without one.
        keeps = platform in {"event", "image"}
        shown = body.get("available") if isinstance(body, dict) else None
        off = shown is False or (shown is True and keeps and "value" not in body)
        if not isinstance(body, dict) or ("value" in body) is off:
            raise RefusedError(
                "bad_request",
                'the body is {"value": ..., "attributes": {}} or {"available": false}',
            )
        stray = sorted(set(body) - _VALUE_FIELDS)
        if stray:
            raise RefusedError("bad_request", f"unknown fields: {', '.join(stray)}")
        attributes = _attributes(body.get("attributes"))
        # The store checks the value and the attributes against the spec,
        # the rate bound and the link bound, in one transaction.
        context_id = new_context_id()
        if keeps and set(body) == {"available"}:
            result = await self._outputs.set_available(
                agent_id, key, available=bool(shown)
            )
        elif platform == "event" and not set(body) & set(_STATE_FIELDS):
            result = await self._outputs.fire(
                agent_id,
                key,
                body["value"],
                context_id=context_id,
                attributes=attributes,
            )
        else:
            result = await self._outputs.set_values(
                agent_id,
                {key: body.get("value")},
                context_id=context_id,
                attributes={key: attributes} if attributes else None,
                states={key: {f: body[f] for f in _STATE_FIELDS if f in body}},
                checked_units=None if row is None else {key: row.spec.get("unit")},
            )
        return json_response(
            {
                "changed": key in result["changed"],
                "value_at": result["at"],
                "context_id": context_id,
            }
        )

    async def _image(self, request: web.Request) -> web.Response:
        """Store the image of an image output. The body is the bytes."""
        key = checked_key(request)
        with self._bodies.hold() as hold:
            try:
                data = bytes(await read_body(request, hold, MAX_IMAGE_BYTES))
            except BodyError as err:
                raise RefusedError(err.code, err.message) from None
            context_id = new_context_id()
            result = await self._outputs.set_image(
                self._agent_of(request), key, data, context_id=context_id
            )
        return json_response(
            {
                "changed": key in result["changed"],
                "value": result["value"],
                "value_at": result["at"],
                "context_id": context_id,
            }
        )

    async def _values(self, request: web.Request) -> web.Response:
        """Write many values in one transaction (``output.set``)."""
        agent_id = self._agent_of(request)
        body = await read_json(request)
        usage = 'the body is {"values": {"<key>": ...}, "attributes": {}}'
        if not isinstance(body, dict) or not isinstance(body.get("values"), dict):
            raise RefusedError("bad_request", usage)
        stray = sorted(set(body) - {"values", "attributes"})
        if stray:
            raise RefusedError("bad_request", f"unknown fields: {', '.join(stray)}")
        values: dict[str, Any] = body["values"]
        if not values:
            raise RefusedError("bad_request", "values names no output")
        for key in values:
            if not _KEY.fullmatch(key):
                raise RefusedError("bad_request", f"{key!r} is not a key")
        attributes = _attributes(body.get("attributes")) or {}
        for key, attrs in attributes.items():
            _attributes(attrs)
            if key not in values:
                msg = f"attributes for {key!r} need a value in values"
                raise RefusedError("bad_request", msg)
        context_id = new_context_id()
        result = await self._outputs.set_values(
            agent_id,
            values,
            context_id=context_id,
            attributes={k: v for k, v in attributes.items() if v} or None,
        )
        return json_response(
            {
                "changed": result["changed"],
                "confirmed": result["confirmed"],
                "value_at": result["at"],
                "context_id": context_id,
            }
        )

    # ------------------------------------------------------------ devices

    async def _device(self, agent_id: str, key: str) -> DeviceRow:
        row = (await self._outputs.device_specs(agent_id)).get(key)
        if row is None:
            raise RefusedError("not_found", f"you have no device {key!r}")
        return row

    async def _put_device(self, request: web.Request) -> web.Response:
        agent_id = self._agent_of(request)
        key = checked_key(request)
        spec = _spec(DeviceSpec.model_validate, key, await read_json(request))
        status = 200
        current = (await self._outputs.device_specs(agent_id)).get(key)
        if current is None:
            try:
                await self._outputs.create(agent_id, "device", spec)
                status = 201
            except StoreError as err:
                if err.code != "key_in_use":
                    raise
                current = await self._device(agent_id, key)
        if current is not None:
            await self._outputs.update(agent_id, "device", current.id, spec)
        row = await self._device(agent_id, key)
        return json_response(row.link(), status=status)

    async def _delete_device(self, request: web.Request) -> web.Response:
        agent_id = self._agent_of(request)
        row = await self._device(agent_id, checked_key(request))
        await self._outputs.delete(agent_id, "device", row.id)
        return web.Response(status=204)
