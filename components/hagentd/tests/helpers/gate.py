"""Hold one command of a load of the HA registries."""

from __future__ import annotations

import asyncio
from typing import Any

from helpers.fake_ha import FakeHA

# The commands of a load.
LISTS = [
    *(
        f"config/{kind}_registry/list"
        for kind in ("entity", "device", "area", "floor", "label")
    ),
    "get_services",
]


class Gate:
    """HA reads the answer to ``command`` at once. It sends the answer when
    the block ends or when the test sets ``open``."""

    def __init__(self, ha: FakeHA, command: str = LISTS[0]) -> None:
        self._ha = ha
        self._command = command
        self.waiting = asyncio.Event()
        self.open = asyncio.Event()

    async def _answer(self, ha: FakeHA, _msg: dict[str, Any]) -> Any:
        if self._command == "get_services":
            answer: Any = {d: dict(s) for d, s in ha.services.items()}
        else:
            kind = self._command.split("/")[1].removesuffix("_registry")
            answer = [dict(e) for e in ha.registry[kind]]
        self.waiting.set()
        await self.open.wait()
        return answer

    def __enter__(self) -> Gate:
        self._ha.handlers[self._command] = self._answer
        return self

    def __exit__(self, *_exc: object) -> None:
        self.open.set()
        self._ha.handlers.pop(self._command, None)
