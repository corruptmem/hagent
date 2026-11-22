"""The code sandbox: bash and Python in an isolated bwrap sandbox.

Design section 19.1 describes it. Spike task-34
(``spikes/task-34/README.md``) tested the design.
"""

from hagent_app.sandbox.component import SandboxComponent, SandboxHandle
from hagent_app.sandbox.launcher import Limits, RunResult, Runtime
from hagent_app.sandbox.service import (
    EffectiveLimits,
    Sandbox,
    SandboxStatus,
    SandboxUids,
    SandboxUnavailableError,
    effective_limits,
)

__all__ = [
    "EffectiveLimits",
    "Limits",
    "RunResult",
    "Runtime",
    "Sandbox",
    "SandboxComponent",
    "SandboxHandle",
    "SandboxStatus",
    "SandboxUids",
    "SandboxUnavailableError",
    "effective_limits",
]
