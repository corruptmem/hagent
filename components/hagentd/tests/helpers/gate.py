"""Hold one command of a load of the HA registries, or one async method."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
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


class Pause:
    """Stop the first call of an async method that ``when`` takes, until the
    block ends or the test sets ``open``. The call stops after the method did
    its work, or before it."""

    def __init__(
        self,
        owner: Any,
        name: str,
        when: Callable[..., bool] = lambda *_a, **_k: True,
        *,
        before: bool = False,
    ) -> None:
        self._owner, self._name, self._when, self._before = owner, name, when, before
        self.waiting = asyncio.Event()
        self.open = asyncio.Event()

    def __enter__(self) -> Pause:
        work = getattr(self._owner, self._name)

        async def stop() -> None:
            self.waiting.set()
            await self.open.wait()

        async def paused(*args: Any, **kwargs: Any) -> Any:
            mine = not self.waiting.is_set() and self._when(*args, **kwargs)
            if mine and self._before:
                await stop()
            result = await work(*args, **kwargs)
            if mine and not self._before:
                await stop()
            return result

        setattr(self._owner, self._name, paused)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.open.set()
        delattr(self._owner, self._name)
