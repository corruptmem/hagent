"""The descriptors of the built-in harnesses: ``pipeline`` and ``code``.

The descriptors stay in this leaf module, so that the agent definition can
read them with no import of the harness packages (``pipeline/`` and
``code/``), which hold the harness code.

``new_agent_order`` puts machine first, then code, then pipeline.
"""

from __future__ import annotations

from typing import Any

from hagent_app.harness.descriptor import DESCRIPTORS, Feature, HarnessDescriptor

# The pipeline harness (ADR 2026-11-22): a handler pipeline with rules,
# templates and model turns that the app runs.
PIPELINE = HarnessDescriptor(
    kind="pipeline",
    title="Pipeline",
    features=frozenset(
        {
            Feature.PRIVATE_STORE,
            Feature.SUB_AGENT,
            Feature.ANALYSIS_WORKSPACE,
            Feature.PARALLEL,
        }
    ),
    definition_fields=frozenset({"models.summary"}),
    tabs=("pipeline", "rules", "versions", "workspace"),
    commands=("review",),
    new_agent_order=2,
)

# The code harness (ADR 2026-11-28): a Python entry function in a git
# repository, a warm sandbox worker, and a conversation that writes and
# fixes the code.
CODE = HarnessDescriptor(
    kind="code",
    title="Code",
    features=frozenset(
        {
            Feature.OPT_IN,
            Feature.REPOSITORY,
            Feature.WORKER,
            Feature.CONVERSATION,
            Feature.CLIENT_LIBRARY,
            Feature.DECLARATIONS,
            Feature.PINS,
            Feature.SHADOW_MODE,
        }
    ),
    definition_fields=frozenset(
        {"operator_instructions", "library_skills", "models.jobs"}
    ),
    # The common fields that the code runtime does not read
    # (design-code-first section 18): pipeline parts, sub-agents, the
    # private memory, the analysis workspace and retrieval into the prompt.
    # ``sandbox.runs_per_turn`` stays: each test run of a code turn counts.
    hidden_fields=(
        "guardrails.max_pipeline_changes_per_day",
        "guardrails.sub_agent_depth",
        "guardrails.rollback",
        "tools.memory",
        "tools.manage",
        "tools.skill",
        "tools.workspace",
        "tools.sandbox",
        "workspace.eviction",
        "tool_results",
        "history",
        "skills",
        "retrieval",
        "knowledge.inject_main",
        "budget.max_tokens",
        "summary",
    ),
    tabs=("repository",),
    commands=("goal", "plan", "shadow", "live"),
    new_agent_order=1,
)


def _machine_prerequisite(config: Any) -> str | None:
    """The availability check of the machine harness (design-machine
    section 14). The import is late, so that this module stays a leaf."""
    from hagent_app.machine.check import check  # noqa: PLC0415 - leaf module

    return check(config)


# The machine harness (ADR 2026-12-08 "Add a sandbox harness with a minimal
# outer shell", design-machine): an Incus system container that runs its
# own agent. The app is the outer shell. It sets no ``conversation``
# feature yet: chat goes over AG-UI (TASK-210.5).
MACHINE = HarnessDescriptor(
    kind="machine",
    title="Machine",
    features=frozenset(),
    definition_fields=frozenset({"operator_instructions"}),
    # The common fields that the outer shell does not read: the machine
    # runs its own loop, tools and memory.
    hidden_fields=(
        *CODE.hidden_fields,
        "sandbox",
        "worker",
        "turns",
        "capabilities",
        "assist",
    ),
    new_agent_order=0,
    prerequisite=_machine_prerequisite,
)

# The kind of a definition with no ``kind`` field.
DEFAULT_KIND = PIPELINE.kind

for _descriptor in (PIPELINE, CODE, MACHINE):
    if _descriptor.kind not in DESCRIPTORS:
        DESCRIPTORS.register(_descriptor)
