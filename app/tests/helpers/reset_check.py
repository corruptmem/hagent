"""A check of each reset of a test: the history after it keeps the tool
pairing (TASK-207).

``StepPersistence`` saves a complete snapshot only of a history that passes
the harness ``is_provider_valid``. A reset that leaves a tool return with
no call, or a call with no return, stops the snapshots of the turn. Import
the fixture ``reset_pairing`` into a test module: it then checks each reset
(``StepsResetCompaction.compact``) of each test in that module. The
fixture keeps the result of each reset and checks them at the end of the
test, so the test still shows the effect of a broken history on the turn.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from hagent_app.code.compaction_steps import StepsResetCompaction
from hagent_app.code.history import pairing_break

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pydantic_ai.messages import ModelMessage

# The result of a reset that keeps the tool pairing.
OK = "ok"


@pytest.fixture(autouse=True)
def reset_pairing(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The result of each reset of the test: ``OK`` or the first break of
    the tool pairing (``pairing_break``). At the end of the test, each
    result must be ``OK``."""
    seen: list[str] = []
    real = StepsResetCompaction.compact

    async def compact(
        self: StepsResetCompaction, messages: list[ModelMessage], ctx: Any
    ) -> list[ModelMessage]:
        compacted = await real(self, messages, ctx)
        if compacted is not messages:
            seen.append(pairing_break(compacted) or OK)
        return compacted

    monkeypatch.setattr(StepsResetCompaction, "compact", compact)
    yield seen
    assert all(result == OK for result in seen), seen


__all__ = ["OK", "reset_pairing"]
