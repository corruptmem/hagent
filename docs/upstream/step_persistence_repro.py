"""Reproduce the per-step cost growth of StepPersistence (TASK-97).

Run from the repository root:

    uv run --directory components/hagentd python \\
        ../../docs/upstream/step_persistence_repro.py 300 file

The first argument is the number of tool steps. The second argument is the
store: ``none`` (no StepPersistence), ``memory`` (InMemoryStepStore), ``file``
(FileStepStore) or ``sqlite`` (SqliteStepStore). The script prints the mean
time of one step for each block of 50 steps. The model is a FunctionModel, so
no provider is called.
"""

from __future__ import annotations

import asyncio
import itertools
import sys
import tempfile
import time
from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import UsageLimits
from pydantic_ai_harness.step_persistence import (
    FileStepStore,
    InMemoryStepStore,
    SqliteStepStore,
    StepPersistence,
    StepStore,
)

INSTRUCTIONS = "x" * 16_000
BLOCK = 50


def make_store(kind: str, folder: Path) -> StepStore | None:
    """The store of the given kind, or None for no StepPersistence."""
    if kind == "none":
        return None
    if kind == "memory":
        return InMemoryStepStore(max_snapshots_per_run=1)
    if kind == "file":
        return FileStepStore(folder, media_store=None, max_snapshots_per_run=1)
    if kind == "sqlite":
        return SqliteStepStore(
            database=str(folder / "runs.db"), max_snapshots_per_run=1
        )
    msg = f"unknown store {kind!r}: use none, memory, file or sqlite"
    raise SystemExit(msg)


async def run(steps: int, kind: str) -> list[float]:
    """Run one agent turn of ``steps`` tool calls; return the step times."""
    stamps: list[float] = []

    def reply(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        stamps.append(time.perf_counter())
        if len(stamps) > steps:
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(parts=[ToolCallPart("noop", {"n": len(stamps)})])

    with tempfile.TemporaryDirectory() as tmp:
        store = make_store(kind, Path(tmp))
        capabilities = [] if store is None else [StepPersistence(store=store)]
        agent = Agent(
            FunctionModel(reply),
            instructions=INSTRUCTIONS,
            capabilities=capabilities,
        )

        @agent.tool_plain
        def noop(n: int) -> str:
            return f"ok {n}"

        await agent.run("go", usage_limits=UsageLimits(request_limit=None))
    return [b - a for a, b in itertools.pairwise(stamps)]


def main() -> None:
    steps, kind = int(sys.argv[1]), sys.argv[2]
    gaps = asyncio.run(run(steps, kind))
    for start in range(0, len(gaps), BLOCK):
        block = gaps[start : start + BLOCK]
        mean_ms = 1000 * sum(block) / len(block)
        print(f"{kind} steps {start}-{start + len(block) - 1}: {mean_ms:.1f} ms/step")


if __name__ == "__main__":
    main()
