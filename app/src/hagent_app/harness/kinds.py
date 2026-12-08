"""The descriptors of the built-in harnesses: ``pipeline`` and ``code``.

The descriptors stay in this leaf module, so that the agent definition can
read them with no import of the harness packages. TASK-208.2 moves the
harness code into the harness packages.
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
            Feature.OPERATOR_INSTRUCTIONS,
            Feature.SHADOW_MODE,
            Feature.LIBRARY_SKILLS,
            Feature.JOB_MODELS,
        }
    ),
)

# The kind of a definition with no ``kind`` field.
DEFAULT_KIND = PIPELINE.kind

for _descriptor in (PIPELINE, CODE):
    if _descriptor.kind not in DESCRIPTORS:
        DESCRIPTORS.register(_descriptor)
