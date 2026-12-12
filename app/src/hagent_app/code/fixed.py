"""The fixed capabilities and worker limits of code agents (TASK-82.1).

Before TASK-82.1, the definition of a code agent held the capability flags
(``capabilities.*``) and the worker limits (``worker.*``). The operator
removed them as settings. Now each code turn gets the same capabilities
(``CAPABILITIES``), and each worker gets the same fixed internal limits
(``WORKER``). The limits protect the host. They are far above normal use,
so that only a runaway worker reaches them.

An old definition that holds the removed fields still loads: the
definition drops them (``agents/definition.py``). One flag has an operator
switch again (TASK-242): the definition field ``trajectory_judge.enabled``
turns the trajectory judge off for one agent (``turn_flags``).

**Test seam.** A test can set other flags or limits for one agent with
``set_for_tests``. The test helpers do this when a test passes
``capabilities`` or ``worker`` to them. ``clear_for_tests`` removes every
test value. The app never calls either function.

This module imports nothing of the app, so that each part of the code
harness can read it.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Capabilities(_Model):
    """The Pydantic AI and harness capabilities of the conversation turns of
    a code agent (design-code-first 19).

    ``docs/design-code-first.md`` section 19 describes each one: what it
    adds, its model calls and its safety rules. ``CAPABILITIES`` holds the
    fixed values. Each capability is on, except ``refine_output``
    (TASK-114: a second request after each final answer that mostly
    restated the answer with more hedges). ``False`` turns a capability
    off for the tests of one part of a turn.
    """

    thinking: bool = True
    announce_working_directory: bool = True
    report_stale_files: bool = True
    current_time: bool = True
    goal: bool = True
    report_tool_errors: bool = True
    handle_deferred_tool_calls: bool = True
    planning: bool = True
    smart_search: bool = True
    tool_search: bool = True
    use_thread_executor: bool = True
    native_compaction: bool = True
    cache_expiry_compaction: bool = True
    cold_cache_reset: bool = True
    memory: bool = True
    advisor: bool = True
    background_tools: bool = True
    file_understanding: bool = True
    web_search: bool = True
    web_fetch: bool = True
    sub_agents: bool = True
    dynamic_workflow: bool = True
    code_mode: bool = True
    trajectory_judge: bool = True
    refine_output: bool = False


class WorkerLimits(_Model):
    """The limits of the warm worker of a code agent (design-code-first
    9.4). ``WORKER`` holds the fixed values.

    The wall time, the CPU time and the memory of one invocation come from
    the sandbox limits (``wall_seconds``, ``cpu_seconds`` and
    ``run_memory_mb``). The worker is one process, so ``run_memory_mb`` is
    its address space limit.

    - ``processes``: the most threads of the worker. The kernel counts each
      thread toward the process limit. bwrap adds two. The guard of the
      app stops a worker with more threads (TASK-187): the kernel limit of
      the worker also holds room for one command of a turn.
    - ``idle_cpu_seconds``: the most CPU time of the worker while no
      invocation runs, for each idle period.
    - ``idle_minutes``: a worker with no invocation for this time stops.
    - ``life_hours`` and ``life_invocations``: the app replaces a worker
      after this time or this count, at the next idle moment.
    - ``output_kb``: the most stdout and stderr of one invocation that the
      record keeps. The app cuts the rest.
    - ``tool_calls``: the most calls of one invocation through the client
      library. Past it, a call fails with ``tool_call_limit``.
    - ``model_calls``: the most ``llm.ask`` and ``llm.decide`` calls of one
      invocation. Past it, a call fails with ``model_call_limit``. The
      ``max_model_calls`` guardrail of the core also applies.
    """

    processes: int = Field(default=32, ge=1, le=64)
    idle_cpu_seconds: int = Field(default=10, ge=1, le=600)
    idle_minutes: int = Field(default=30, ge=1, le=1440)
    life_hours: int = Field(default=24, ge=1, le=168)
    life_invocations: int = Field(default=10_000, ge=1, le=1_000_000)
    output_kb: int = Field(default=64, ge=1, le=1024)
    tool_calls: int = Field(default=100_000, ge=1, le=10_000_000)
    model_calls: int = Field(default=1000, ge=0, le=100_000)


# The fixed capabilities of each code turn.
CAPABILITIES = Capabilities()
# The fixed internal limits of each worker.
WORKER = WorkerLimits()

# The test values, by agent ID (the test seam).
_TEST_CAPABILITIES: dict[str, Capabilities] = {}
_TEST_WORKER: dict[str, WorkerLimits] = {}


def capabilities_of(agent_id: str) -> Capabilities:
    """The capabilities of the turns of the agent ``agent_id``."""
    return _TEST_CAPABILITIES.get(agent_id, CAPABILITIES)


class _JudgeSwitch(Protocol):
    @property
    def enabled(self) -> bool: ...


class _HasJudgeSwitch(Protocol):
    @property
    def trajectory_judge(self) -> _JudgeSwitch: ...


def turn_flags(agent_id: str, definition: _HasJudgeSwitch) -> Capabilities:
    """The capabilities of one turn of the agent ``agent_id``: the fixed
    flags, with the trajectory judge off when the operator switch of the
    definition is off (TASK-242)."""
    flags = capabilities_of(agent_id)
    if flags.trajectory_judge and not definition.trajectory_judge.enabled:
        return flags.model_copy(update={"trajectory_judge": False})
    return flags


def worker_limits_of(agent_id: str) -> WorkerLimits:
    """The limits of the worker of the agent ``agent_id``."""
    return _TEST_WORKER.get(agent_id, WORKER)


def set_for_tests(
    agent_id: str,
    *,
    capabilities: Capabilities | None = None,
    worker: WorkerLimits | None = None,
) -> None:
    """Set other capabilities or worker limits for one agent. Only tests
    call it."""
    if capabilities is not None:
        _TEST_CAPABILITIES[agent_id] = capabilities
    if worker is not None:
        _TEST_WORKER[agent_id] = worker


def clear_for_tests() -> None:
    """Remove every test value."""
    _TEST_CAPABILITIES.clear()
    _TEST_WORKER.clear()
