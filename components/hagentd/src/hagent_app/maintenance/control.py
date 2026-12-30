"""The maintenance mode for a program on the host (TASK-288, design-machine
section 22.6).

The control socket of the app (``hagent_app.backup.control``) carries the command
``maintenance`` with a JSON object: ``{"do": "start", ...}``. Only the root user in
the app container can open the socket. No HTTP route changes, so the login keeps
its full strength.
"""

from __future__ import annotations

import json
from typing import Any

from hagent_app.http.errors import ApiError
from hagent_app.maintenance.service import Maintenance

COMMAND = "maintenance"
STARTING = "starting"


class MaintenanceControl:
    """Runs one command and answers ``{ok, status}`` or ``{ok, code, error}``. The
    command ``state`` answers ``{ok, state, fault}``: it is small for each number of
    agents. Both ask Incus again before they answer ``maintenance``, because a
    deployment stops the app after this answer."""

    def __init__(self, maintenance: Maintenance) -> None:
        self._maintenance = maintenance

    async def __call__(self, argument: str) -> dict[str, Any]:
        maintenance = self._maintenance
        if not maintenance.active:
            return _refusal(STARTING, "the app starts or stops")
        try:
            body = json.loads(argument)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _refusal("invalid_request", "no JSON object")
        action = body.pop("do", None)
        try:
            match action:
                case "start":
                    await maintenance.plan(body, host=True)
                case "cancel":
                    await maintenance.cancel()
                case "end":
                    await maintenance.end()
                case "status":
                    await maintenance.check()
                case "state":
                    await maintenance.check()
                    return {"ok": True} | await maintenance.short()
                case _:
                    return _refusal("invalid_request", "an unknown action")
            return {"ok": True, "status": await maintenance.view()}
        except ApiError as err:
            return _refusal(err.code, err.message)


def _refusal(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "error": message}
