"""The channel routes of the managed inputs (design-machine section 5.3.1,
TASK-271).

A **managed input** is an HA entity that the agent defines and that a person or
an automation changes in HA. Each change becomes an item in an inbox of the
agent. The routes use ``InputsComponent``. The rules:

- own inputs only: the agent ID comes from the socket (section 3.1), never
  from the path or the body. A key of another agent is an unknown key;
- the limits of the outputs also bound the inputs (``output_routes``);
- ``PUT`` with the same body changes nothing and keeps the value, so an agent
  can send its specs at each start;
- ``POST /inputs/<key>/value`` sets a value with no inbox item.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web
from pydantic import ValidationError

from hagent_app.http.errors import json_response
from hagent_app.inputs.spec import InputSpec, parse_spec
from hagent_app.machine.bodies import read_json
from hagent_app.machine.output_routes import (
    RefusedError,
    checked_key,
    spec_problem,
    with_warning,
    wrapped,
)

if TYPE_CHECKING:
    from hagent_app.inputs.component import InputsComponent


def _spec(key: str, body: Any) -> InputSpec:
    """The checked spec of a ``PUT`` body. The path holds the key."""
    if not isinstance(body, dict):
        raise RefusedError("bad_request", "the body is a JSON object")
    if body.get("key", key) != key:
        raise RefusedError(
            "bad_request", "the key of the body is not the key of the path"
        )
    try:
        return parse_spec({**body, "key": key})
    except ValidationError as err:
        raise spec_problem(err) from None


class InputRoutes:
    """``/inputs...``. ``error`` builds a hagent error response
    (``channel.channel_error``)."""

    def __init__(
        self,
        inputs: InputsComponent,
        error: Callable[..., web.Response],
        agent_of: Callable[[web.Request], str],
    ) -> None:
        self._inputs = inputs
        self._error = error
        self._agent_of = agent_of

    def add(self, app: web.Application) -> None:
        def wrap(handler: Callable[[web.Request], Any]) -> Any:
            return wrapped(handler, self._error)

        app.router.add_get("/inputs", wrap(self._list))
        app.router.add_put("/inputs/{key}", wrap(self._put))
        app.router.add_delete("/inputs/{key}", wrap(self._delete))
        app.router.add_post("/inputs/{key}/value", wrap(self._value))

    async def _list(self, request: web.Request) -> web.Response:
        rows = await self._inputs.rows(self._agent_of(request))
        return json_response({"inputs": [r.public() for r in rows]})

    async def _put(self, request: web.Request) -> web.Response:
        spec = _spec(checked_key(request), await read_json(request))
        row, created = await self._inputs.put(self._agent_of(request), spec)
        old = self._inputs.integration_too_old()
        return json_response(
            with_warning("inputs", row.public(), old=old),
            status=201 if created else 200,
        )

    async def _delete(self, request: web.Request) -> web.Response:
        await self._inputs.delete(self._agent_of(request), checked_key(request))
        return web.Response(status=204)

    async def _value(self, request: web.Request) -> web.Response:
        key = checked_key(request)
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) != {"value"}:
            raise RefusedError("bad_request", 'the body is {"value": ...}')
        row, changed = await self._inputs.set_value(
            self._agent_of(request), key, body["value"]
        )
        return json_response(
            {
                "changed": changed,
                "value": row.value,
                "value_at": row.value_at,
                "context_id": row.context_id,
            }
        )
