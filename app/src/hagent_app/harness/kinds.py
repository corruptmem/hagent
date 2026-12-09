"""The descriptors of the built-in harnesses: ``pipeline`` and ``code``.

The descriptors stay in this leaf module, so that the agent definition can
read them with no import of the harness packages (``pipeline/`` and
``code/``), which hold the harness code.

``new_agent_order`` puts code before pipeline. The machine harness
(TASK-210) takes 0 when it exists.
"""

from __future__ import annotations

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

# The kind of a definition with no ``kind`` field.
DEFAULT_KIND = PIPELINE.kind

for _descriptor in (PIPELINE, CODE):
    if _descriptor.kind not in DESCRIPTORS:
        DESCRIPTORS.register(_descriptor)
