"""Constants of the hagent integration."""

from typing import Final

DOMAIN: Final = "hagent"
MANUFACTURER: Final = "hagent"

CONF_SECRET: Final = "secret"  # noqa: S105 - a key name, not a secret

DEFAULT_PORT: Final = 8099
LINK_PATH: Final = "/api/link/ws"
PROTOCOL_VERSION: Final = 1
# The link revision that added managed outputs (task-64).
OUTPUTS_REVISION: Final = 2
# The link revision that added the blocked fingerprints of a code agent
# (TASK-66.8.1). The field ``blocked`` lists them.
BLOCKED_REVISION: Final = 3
# The link revision that added the inputs of an agent (TASK-83, TASK-271):
# the snapshot field ``inputs`` and the command ``input``.
INPUTS_REVISION: Final = 4
# The translation key and the issue ID prefix of the repair issue of a code
# agent with blocked fingerprints.
ISSUE_BLOCKED: Final = "code_agent_blocked"
# The link revision that added the spent budgets of an agent (TASK-131): the
# snapshot field ``budgets``.
BUDGETS_REVISION: Final = 5
# The link revision that added the managed devices of an agent (TASK-137):
# the snapshot field ``devices`` and the output field ``device``.
DEVICES_REVISION: Final = 6
# The link revision that added the approval delivery problems (TASK-138):
# the ``hello`` field and the message ``approval_delivery``.
DELIVERY_REVISION: Final = 7
# The link revision from which a code agent in shadow mode keeps its outputs
# and devices in its snapshot (TASK-150). An app before it sends empty lists
# for such an agent, so the runtime removes the entities then.
SHADOW_OUTPUTS_REVISION: Final = 8
# The link revision that added the output field ``attributes`` (TASK-152).
# An app before it sends no attributes: the entity then has none. Since
# revision 17 (TASK-253) an attribute value can be any JSON value. The entity
# keeps each value that HA can encode, so it needs no revision check.
ATTRIBUTES_REVISION: Final = 9
# The link revision that added the run durations of an agent (TASK-153):
# the snapshot fields ``last_invocation`` and ``last_turn``. An app before it
# sends neither: the duration sensors then show unknown.
DURATIONS_REVISION: Final = 10
LAST_INVOCATION: Final = "last_invocation"
LAST_TURN: Final = "last_turn"
# The link revision that added the open pins of a code agent (TASK-158): the
# snapshot field ``pins`` (``open`` and ``titles``). An app before it sends
# no field: the open pins sensor then shows unknown.
PINS_REVISION: Final = 11
PINS: Final = "pins"
# The most pin titles that the sensor shows as an attribute.
MAX_PIN_TITLES: Final = 20
# The names that HA sets itself. An output attribute with such a name could
# hide or replace the value of HA, so the entity drops it (TASK-152). The app
# refuses them too; this check also covers an app that does not.
RESERVED_ATTRIBUTES: Final = frozenset(
    {
        "assumed_state",
        "attribution",
        "device_class",
        "editable",
        "entity_picture",
        "friendly_name",
        "icon",
        "last_reset",
        "options",
        "restored",
        "state_class",
        "supported_features",
        "unit_of_measurement",
    }
)
# The translation key and the issue ID prefix of the repair issue of the
# approval delivery problems (TASK-138).
ISSUE_APPROVAL_DELIVERY: Final = "approval_delivery"
# The most problems and characters of one problem that the issue shows.
MAX_DELIVERY_PROBLEMS: Final = 20
MAX_PROBLEM_CHARS: Final = 500
# The link revision that added the credit balance (TASK-186): the ``hello``
# field and the message ``credit``. ``low`` raises one repair issue (the
# translation key and the issue ID prefix ``low_credit``). An app before it
# sends no field: the issue then does not change.
CREDIT_REVISION: Final = 12
CREDIT: Final = "credit"
ISSUE_LOW_CREDIT: Final = "low_credit"
# The link revision that added the spend comparison (TASK-293.12): the ``hello``
# field and the message ``spend``. ``differs`` raises one repair issue (the
# translation key and the issue ID prefix ``spend_difference``). An app before it
# sends no field: the issue then does not change.
SPEND_REVISION: Final = 25
SPEND: Final = "spend"
ISSUE_SPEND_DIFFERENCE: Final = "spend_difference"
# The repair issue when another installation of the app answers at the address of
# the entry (TASK-293.15): the translation key and the issue ID prefix.
ISSUE_ANOTHER_APP: Final = "another_app"
# The link revision that added the database size (TASK-219): the ``hello``
# field and the message ``database``. ``large`` raises one repair issue (the
# translation key and the issue ID prefix ``database_size``). An app before
# it sends no field: the issue then does not change.
DATABASE_REVISION: Final = 13
DATABASE: Final = "database"
ISSUE_DATABASE_SIZE: Final = "database_size"
# The link revision that added the radio tap (TASK-254.1): the ``hello``
# field and the message ``radio`` from the app, and the command
# ``radio_records`` from the integration. An app before it sends no field:
# the tap then stays off.
RADIO_REVISION: Final = 18
RADIO: Final = "radio"
RADIO_RECORDS: Final = "radio_records"
# The link revision that added the field ``inbox`` of the command ``invoke``
# (TASK-266.2). An app before it ignores the field, so the action refuses it.
INBOX_REVISION: Final = 19
# The link revision that added the light inputs (TASK-275). Revision 21 added more
# kinds of entities and options (TASK-272).
# Revision 24 added the snapshot field ``cost_day_start`` (TASK-292.36). An app
# before it sends no field: the cost sensor then has no ``last_reset``.
COST_DAY_START: Final = "cost_day_start"
# The link revision that added the field ``result_key`` of the command ``invoke``
# (TASK-293.4). An app before it ignores the field, so the action refuses it.
RESULT_KEY_REVISION: Final = 26
MAX_RESULT_KEY: Final = 200
# The revision of this integration: the upgrade request of the link names it, so
# that the app sends only what this integration can handle.
PROTOCOL_REVISION: Final = 28
REVISION_HEADER: Final = "X-Hagent-Integration-Revision"
# The option of the config entry that allows the radio tap. True (the
# default) lets the app start it. False keeps it off, also when the app asks.
CONF_RADIO_TAP: Final = "radio_tap"
# The option that lets the app read and change the config files (TASK-300). False
# (the default) refuses each call before it touches a file.
CONF_CONFIG_FILES: Final = "config_files"
CONFIG_FILES: Final = "config_files"
CONFIG_FILES_RESULT: Final = "config_files_result"
CONFIG_FILES_STATE: Final = "config_files_state"
# The link revision that added these messages.
CONFIG_FILES_REVISION: Final = 27
# TASK-303 (revision 28): the true ``last_reported`` of the states.
LAST_REPORTED: Final = "last_reported"
LAST_REPORTED_RESULT: Final = "last_reported_result"
# The repair issue of a change that a stop of HA cut, and that did not end.
ISSUE_CONFIG_FILES: Final = "config_files_cut"
# The model text of a managed device that sets none.
DEVICE_MODEL: Final = "Agent device"
# The translation keys and the issue ID prefixes of the repair issues of a
# spent agent budget and of the spent installation budget (TASK-131).
ISSUE_AGENT_BUDGET: Final = "agent_budget_spent"
ISSUE_INSTALLATION_BUDGET: Final = "installation_budget_spent"
# The link revision that added the spent budgets of the harnesses
# (TASK-208.6): the ``hello`` field and the message
# ``installation_budgets``. Each item raises one repair issue (the
# translation keys and the issue ID prefixes below). With the field, the
# installation items of the snapshots raise no issue.
INSTALLATION_BUDGETS_REVISION: Final = 14
INSTALLATION_BUDGETS: Final = "installation_budgets"
ISSUE_HARNESS_BUDGET: Final = "harness_budget_spent"
# The issue of the budget that revision 15 removed (TASK-231.6). The
# integration only deletes it.
ISSUE_NO_AGENT_BUDGET: Final = "no_agent_budget_spent"
# The snapshot field of the git size warning of a code agent (link revision
# 14, TASK-66.21), and the translation key and the issue ID prefix of its
# repair issue.
REPO_SIZE: Final = "repo_size"
ISSUE_REPO_SIZE: Final = "repo_too_large"
# An agent snapshot field (review R2): the app left out the outputs for their
# size. The output entities then show unavailable.
OUTPUTS_WITHHELD: Final = "outputs_withheld"
# Attachments travel as base64 in an invoke command (see docs/link.md).
MAX_MESSAGE_BYTES: Final = 16 * 1024 * 1024
# The app accepts at most this many attachment bytes per invocation.
MAX_ATTACHMENT_BYTES: Final = 8 * 1024 * 1024

# hagent.invoke (design section 9.2).
SERVICE_INVOKE: Final = "invoke"
ATTR_DATA: Final = "data"
ATTR_WAIT: Final = "wait"
ATTR_TIMEOUT: Final = "timeout"
ATTR_ON_TIMEOUT: Final = "on_timeout"
ATTR_INBOX: Final = "inbox"
ATTR_RESULT_KEY: Final = "result_key"
DEFAULT_TIMEOUT: Final = 30.0
MAX_TIMEOUT: Final = 3600.0
# The integration waits this much longer than the app timeout, so that the
# app can answer with its own timeout result first.
TRANSPORT_GRACE: Final = 10.0
# Commands other than invoke.
COMMAND_TIMEOUT: Final = 15.0

EVENT_RESULT: Final = "hagent_result"

# Reconnect back-off in seconds.
BACKOFF_INITIAL: Final = 1.0
BACKOFF_MAX: Final = 60.0
# The back-off starts again after a connection that stayed open for this time.
# A connection that drops sooner counts as a failure: each connect writes the
# state of every entity.
STABLE_SECONDS: Final = 60.0

# HA limits a state to 255 characters.
STATE_MAX_CHARS: Final = 255


def signal_agents(entry_id: str) -> str:
    """The dispatcher signal for a change of the agent list or an agent."""
    return f"{DOMAIN}_agents_{entry_id}"


def signal_agent(entry_id: str, agent_id: str) -> str:
    """The dispatcher signal for a change of one agent (TASK-179). Only the
    entities of that agent receive it."""
    return f"{DOMAIN}_agent_{entry_id}_{agent_id}"


def signal_connection(entry_id: str) -> str:
    """The dispatcher signal for a change of the link state."""
    return f"{DOMAIN}_connection_{entry_id}"


# The time for the bytes of an image, in seconds. HA itself waits 10 s.
IMAGE_TIMEOUT: Final = 9
