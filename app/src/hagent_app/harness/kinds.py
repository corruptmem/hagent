"""The descriptors of the built-in harnesses: ``pipeline`` and ``code``.

The descriptors stay in this leaf module, so that the agent definition can
read them with no import of the harness packages (``pipeline/`` and
``code/``), which hold the harness code.

``new_agent_order`` puts machine first, then code, then pipeline.
"""

from __future__ import annotations

from typing import Any

from hagent_app.harness.descriptor import (
    DESCRIPTORS,
    RUNTIME_FIELDS,
    Feature,
    HarnessDescriptor,
)

# The pipeline harness (ADR 2026-11-22): a handler pipeline with rules,
# templates and model turns that the app runs.
PIPELINE = HarnessDescriptor(
    kind="pipeline",
    title="Pipeline",
    features=frozenset(
        {
            Feature.KNOWLEDGE_STORES,
            Feature.PRIVATE_STORE,
            Feature.SUB_AGENT,
            Feature.ANALYSIS_WORKSPACE,
            Feature.PARALLEL,
        }
    ),
    definition_fields=frozenset(
        {
            "models.summary",
            "budget.max_tool_calls",
            "budget.max_tokens",
            *RUNTIME_FIELDS,
        }
    ),
    tabs=("pipeline", "rules", "versions", "workspace"),
    commands=("review",),
    new_agent_order=2,
    # The harness settings of pipeline agents (TASK-208.4), in display
    # order. The budget settings come first for each harness.
    # The pipeline has no ``job_models``: its turns take the summary model
    # from the definition (``models.summary``).
    settings=(
        "allowed_models",
        "decision_models",
        "default_cache_lifetime",
        "review_prompt",
        "summary_instructions",
        "workspace_quota_mb",
        "workspace_max_entries",
        "tool_result_threshold_chars",
        "tool_result_retention_days",
        "sandbox_limits",
        "sandbox_min_free_disk_mb",
        "rule_backtest_cases",
        "rule_backtest_seconds",
        # TASK-219: the retention of the turns.
        "pipeline_retention",
    ),
)

# The code harness (ADR 2026-11-28): a Python entry function in a git
# repository, a warm sandbox worker, and a conversation that writes and
# fixes the code.
CODE = HarnessDescriptor(
    kind="code",
    title="Code",
    features=frozenset(
        {
            Feature.KNOWLEDGE_STORES,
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
        {
            "operator_instructions",
            "library_skills",
            "models.jobs",
            "trajectory_judge.enabled",
            # TASK-66.11.1: the remote of the agent repository.
            "remote",
        }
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
        "summary",
    ),
    tabs=("repository",),
    commands=("goal", "plan", "shadow", "live"),
    new_agent_order=1,
    # The harness settings of code agents (TASK-208.4), in display order.
    # The budget settings come first for each harness. The retention
    # settings of the code harness (TASK-66.16) go at the end of this list.
    settings=(
        "allowed_models",
        "job_models",
        "decision_models",
        "refusal_fallback_model",
        "default_cache_lifetime",
        "library_skills_default",
        "summary_instructions",
        "workspace_quota_mb",
        "workspace_max_entries",
        "sandbox_limits",
        "sandbox_min_free_disk_mb",
        "repo_git_warning_mb",
        "commit_reminder_hours",
        "code_retention",
    ),
)


# The rows of the definition view of a machine agent (TASK-210.13): the
# definition fields that the machine path reads, and who reads each one.
# The operator instructions have their own control, not a row.
MACHINE_SHOWN_FIELDS = (
    # The router picks the harness by the kind; GET /self names both.
    "name",
    "kind",
    # GET /self lists the chat model first; the default agent takes it.
    "models.chat",
    # The HA path of the channel resolves the scope (``agent_scope``,
    # TASK-248).
    *(
        f"tools.ha.{scope}.{target}"
        for scope in ("read", "control")
        for target in ("all", "entities", "devices", "areas", "floors", "labels")
    ),
    "tools.ha.read.domains",
    "tools.ha.control.domains",
    "tools.ha.services.any",
    "tools.ha.services.allow",
    "tools.ha.admin",
    "inputs.entities",
    "inputs.devices",
    # The ``/radio`` routes and the radio triggers (TASK-254.3).
    "tools.radio",
    # The ``/outputs`` routes refuse a value change past this bound
    # (TASK-241.5).
    "guardrails.max_output_changes",
    # The attached skills go into ``/hagent/run/skills`` (TASK-210.21).
    "skills",
    # The peer checks read the limits of the receiver. ``peers.send_to``
    # stays hidden: the machine cannot send to a peer yet (no ``/a2a``).
    "peers.accept_from",
    "peers.max_depth",
    "peers.max_per_hour",
    # ``assist.enabled`` stays hidden: the machine harness refuses Assist
    # until Assist is designed for machines, and the definition forces it
    # off (``AgentDefinition._machine_assist``).
    # The meter reads the daily budget for each model call of the channel.
    "budget.daily_usd",
    # The router reads the queue settings and the on-failure result.
    "concurrency.mode",
    "concurrency.queue_size",
    "concurrency.coalesce",
    "concurrency.coalesce_sources",
    "concurrency.coalesce_max_changes",
    "on_failure.mode",
    "on_failure.value",
    # ``machine.egress`` stays hidden until the permissions panel edits it
    # (TASK-210.28). The egress proxy reads it (TASK-210.39).
    # The pin notifier reads the opt-in of critical notices (TASK-210.16).
    "machine.notify_critical",
)


def _machine_prerequisite(config: Any) -> str | None:
    """The availability check of the machine harness (design-machine
    section 14). The import is late, so that this module stays a leaf."""
    from hagent_app.machine.check import check  # noqa: PLC0415 - leaf module

    return check(config)


# The machine harness (ADR 2026-12-08 "Add a sandbox harness with a minimal
# outer shell", design-machine): an Incus system container that runs its
# own agent. The app is the outer shell. It sets no ``conversation``
# feature: the chat goes through the inbox (feature ``inbox``, TASK-210.16,
# TASK-210.10). The agent posts
# messages and pins them with the pin store of code agents, so it has the
# feature ``pins``: the pin routes, the notices and the HA sensor.
MACHINE = HarnessDescriptor(
    kind="machine",
    title="Machine",
    features=frozenset({Feature.PINS, Feature.INBOX}),
    # The machine has no agent.toml (TASK-82.2). It keeps the runtime
    # settings that the surface applies to it in its definition: the
    # router reads ``concurrency`` and ``on_failure`` for each agent. The
    # machine creates no schedules, makes no model call through the app
    # models and has no tool results, so it does not take ``scheduling``,
    # ``models.cache_lifetime`` or ``tool_results`` (TASK-210.13).
    definition_fields=frozenset(
        {
            "operator_instructions",
            "concurrency",
            "on_failure",
            "machine.egress",
            "machine.notify_critical",
            "machine.limits",
            # TASK-241.7: the remote of each registered repository.
            "machine.repos",
        }
    ),
    # The definition view shows only the fields that the machine path reads
    # (TASK-210.13). The machine runs its own loop, tools and memory, so
    # most common fields do not apply. ``test_machine_fields.py`` proves
    # that the machine path reads each one.
    shown_fields=MACHINE_SHOWN_FIELDS,
    new_agent_order=0,
    prerequisite=_machine_prerequisite,
    # The harness settings of machine agents (TASK-208.4): the budgets, the
    # models that the channel model API allows, and the limits of the stored
    # spans (TASK-210.18). The other machine limits stay in the ``machine``
    # options section (TASK-210.3).
    # TASK-210.30: the skills of a new machine agent. A machine agent loads
    # only installed skills (``machine/metadata.py``), so the default set of
    # the library skills of code agents does not apply: the default is none.
    # TASK-210.40: the networks of the home that the egress proxy refuses.
    settings=(
        "allowed_models",
        "library_skills_default",
        "trace_limits",
        "egress_refused_networks",
    ),
    setting_defaults={"library_skills_default": ()},
    # The Code tab of a machine agent shows its machine: the versions,
    # the revert and /mnt/broken (TASK-210.7).
    tabs=("machine",),
)

# The kind of a definition with no ``kind`` field.
DEFAULT_KIND = PIPELINE.kind

for _descriptor in (PIPELINE, CODE, MACHINE):
    if _descriptor.kind not in DESCRIPTORS:
        DESCRIPTORS.register(_descriptor)
