"""The test invocation, ``POST api/agents/{id}/test`` (task-12, task-18 AC 5).

A test invocation runs one dry-run agent turn. TASK-255.3 removed the
pipeline harness, whose turns ran the tests of this route. The app keeps
the route; this file keeps the check of its wiring.
"""

from __future__ import annotations

from hagent_app.router import RouterComponent


def test_app_wires_the_definition_check_into_the_router() -> None:
    from hagent_app.agents import AgentsComponent  # noqa: PLC0415
    from hagent_app.app import default_components  # noqa: PLC0415

    components = default_components()
    [router] = [c for c in components if isinstance(c, RouterComponent)]
    [agents] = [c for c in components if isinstance(c, AgentsComponent)]
    # The router gets the narrow checker, not a method of the agents
    # component (task-31.2 review N1).
    assert router.definition_check is agents.definition_check
