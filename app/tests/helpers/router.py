"""A router with the built-in harnesses bound, as the app binds them.

The app binds the code harness in ``default_components`` (TASK-208.5). A
test that builds its own router uses ``make_router``, so that code agents
run as in the app. TASK-255.3 removed the pipeline harness.
"""

from __future__ import annotations

from typing import Any

from hagent_app.code.harness import CodeHarness
from hagent_app.router import RouterComponent


def make_router(*, tools: Any = None, models: Any = None) -> RouterComponent:
    """A router with the code harness (``router.code``) bound."""
    router = RouterComponent(tools=tools, models=models)
    router.harnesses.bind(CodeHarness(lambda: router.code))
    return router
