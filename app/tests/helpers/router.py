"""A router with the built-in harnesses bound, as the app binds them.

The app binds the pipeline harness and the code harness in
``default_components`` (TASK-208.5). A test that builds its own router
uses ``make_router``, so that pipeline and code agents run as in the app.
"""

from __future__ import annotations

from typing import Any

from hagent_app.code.harness import CodeHarness
from hagent_app.harness.kinds import PIPELINE
from hagent_app.pipeline.harness import PipelineHarness
from hagent_app.pipeline.rules.checks import PipelineRuleChecks
from hagent_app.pipeline.tools import PIPELINE_TOOLS
from hagent_app.router import RouterComponent
from hagent_app.tools import ToolsComponent


def make_router(
    turns: Any = None,
    *,
    tools: Any = None,
    rules: Any = None,
    models: Any = None,
) -> RouterComponent:
    """A router with the pipeline harness (``turns``, ``rules``) and the
    code harness (``router.code``) bound."""
    router = RouterComponent(tools=tools, models=models)
    router.harnesses.bind(PipelineHarness(router, turns, rules=rules))
    router.harnesses.bind(CodeHarness(lambda: router.code))
    return router


def pipeline_of(router: RouterComponent) -> PipelineHarness:
    """The pipeline harness that is bound to ``router``."""
    harness = router.harnesses.get(PIPELINE.kind)
    assert isinstance(harness, PipelineHarness)
    return harness


def with_pipeline_tools(tools: ToolsComponent) -> ToolsComponent:
    """``tools`` with the pipeline tools and the rule checks, as
    ``default_components`` gives them (TASK-208.5)."""
    tools.harness_tools = PIPELINE_TOOLS
    tools.rule_checks = PipelineRuleChecks()
    return tools
