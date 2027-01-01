"""The descriptor of the built-in harness: ``machine``.

The descriptor stays in this leaf module, so that the agent definition can
read it with no import of the package ``machine/``, which holds the harness
code.

TASK-255.3 removed the pipeline harness and TASK-255.4 the code harness. A
stored agent of the kind ``pipeline`` (``LEGACY_KIND``) or ``code`` stays in
the database, but no harness takes it: the agent reads skip it
(``agents/store.py``).
"""

from __future__ import annotations

from typing import Any

from hagent_app.harness.descriptor import (
    DESCRIPTORS,
    Feature,
    HarnessDescriptor,
)

# The image of a new machine agent when the person names no other one
# (TASK-281.4): a tagged release of the default agent in this repository.
DEFAULT_IMAGE_URL = (
    "https://github.com/corruptmem/hagent"
    "/releases/download/default-template-v1.2.1/machine.tar.xz"
)

# The rows of the definition view of a machine agent (TASK-210.13): the
# definition fields that the machine path reads, and who reads each one.
# The operator instructions have their own control, not a row.
MACHINE_SHOWN_FIELDS = (
    # The router picks the harness by the kind; GET /self names both.
    "name",
    "kind",
    # The HA path of the channel resolves the scope (``agent_scope``,
    # TASK-248).
    *(
        f"tools.ha.{scope}.{target}"
        for scope in ("read", "control")
        for target in ("all", "entities", "devices", "areas", "floors", "labels")
    ),
    "tools.ha.read.domains",
    "tools.ha.control.domains",
    "tools.ha.read.except",
    "tools.ha.control.except",
    "tools.ha.services.any",
    "tools.ha.services.allow",
    "tools.ha.admin",
    # The ``/automations`` routes (TASK-290).
    "tools.ha.automations.view",
    "tools.ha.automations.run.all",
    "tools.ha.automations.run.entities",
    "tools.ha.automations.propose",
    "tools.ha.automations.change",
    "inputs.entities",
    "inputs.devices",
    # The ``/radio`` routes and the radio triggers (TASK-254.3).
    "tools.radio",
    # The ``/notes`` routes (TASK-291).
    "tools.notes",
    # The ``/config-files`` routes (TASK-300).
    "tools.config_files",
    "guardrails.max_ha_changes",
    # The ``/outputs`` routes enforce these bounds (TASK-241.5).
    "guardrails.max_outputs",
    "guardrails.max_output_changes",
    "guardrails.output_keys",
    "guardrails.output_platforms",
    # The attached skills go into ``/hagent/skills`` (TASK-210.21).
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
    # The router reads the limit of the items and the on-failure result.
    "concurrency.max_unanswered",
    "concurrency.when_full",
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
# own agent. The app is the outer shell. The chat goes through the inbox
# (feature ``inbox``, TASK-210.16). The agent posts messages and pins them
# (feature ``pins``): the pin routes, the notices and the HA sensor.
MACHINE = HarnessDescriptor(
    kind="machine",
    title="Machine",
    features=frozenset({Feature.PINS, Feature.INBOX}),
    definition_fields=frozenset(
        {
            "operator_instructions",
            "machine.egress",
            "machine.egress_ends",
            "machine.egress_standard",
            "machine.notify_critical",
            "machine.limits",
            "machine.effort_caps",
            "machine.provider_tools",
            # TASK-241.7: the remote of each registered repository.
            "machine.repos",
            # TASK-297.1: the skills and the settings of the template.
            "machine.template",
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
    # models that the channel model API allows, the limits of the stored
    # spans (TASK-210.18) and the retention of the audit and chat rows
    # (TASK-66.16). The other machine limits stay in the ``machine`` options
    # section (TASK-210.3).
    # TASK-210.30: the skills of a new machine agent. The default is none.
    # TASK-210.40: the networks of the home that the egress proxy refuses.
    settings=(
        "allowed_models",
        "library_skills_default",
        "trace_limits",
        "record_retention",
        "egress_refused_networks",
        # TASK-321: the developer hosts that an agent can use with one switch.
        "egress_standard_hosts",
        # TASK-264.2: the image of a new machine agent.
        "default_image",
    ),
    setting_defaults={
        "library_skills_default": (),
        "default_image": DEFAULT_IMAGE_URL,
    },
    # The Code tab shows the machine of the agent: the versions,
    # the revert and /mnt/broken (TASK-210.7).
    tabs=("machine",),
)

# The kind of a stored definition with no ``kind`` field: the removed
# pipeline harness (TASK-255.3). No harness takes it, so a definition with
# no kind is not valid, and the agent reads skip a stored agent of it.
LEGACY_KIND = "pipeline"
# The kind that an agent ID with no agents row reads as: the meter and the
# settings take its budgets and its settings from this harness. Before
# TASK-255.3 it was the pipeline harness.
UNKNOWN_AGENT_KIND = MACHINE.kind

if MACHINE.kind not in DESCRIPTORS:
    DESCRIPTORS.register(MACHINE)
