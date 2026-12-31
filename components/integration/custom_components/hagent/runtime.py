"""The runtime of one hagent config entry.

``HagentRuntime`` owns the link client and the agent list that the app
sends. It keeps HA in step with the app:

- After each connect, the app sends the full agent list. The runtime
  removes the device of each agent that is not in the list, also an agent
  that the user deleted while the link was down.
- An ``agent`` message adds or updates one agent. An ``agent_removed``
  message removes its device, and so all its entities.
- When an agent stops allowing Assist, the runtime removes its
  conversation entity, also when it stopped while the entry was not loaded.
- A ``result`` message that no caller received as response data fires the
  ``hagent_result`` event (design section 9.2).
- Managed outputs (link revision 2, task-64): each agent snapshot holds
  the complete list of the managed outputs of the agent. The runtime
  removes the entity of each output that left the list. After a connect,
  it also removes each output entity of an agent whose list does not name
  it. A snapshot without the field ``outputs`` (an app of revision 1)
  changes no output entity. An app of revision 2 leaves the field out when
  it cannot read the outputs or when the snapshot is too large. The
  runtime then keeps the last output list of the agent, so the entities
  keep their values. A list from before the connection only keeps the
  entities: they are not available until the app sends the list again.
- Blocked fingerprints (link revision 3, TASK-66.8.1): the snapshot of a
  code agent lists the failures that the agent could not fix in its fix
  attempts. Since TASK-82.4 the list holds the failures that three issues
  turns did not fix, and the issue is a notification only (severity
  warning): the agent keeps going. The runtime raises an HA repair issue
  for an agent with a non-empty list, and removes it when the list is
  empty, when the agent goes, and when the config entry is removed. A
  snapshot without the field (an older app) changes no issue.
- Managed inputs (link revision 4, TASK-83, TASK-271): each snapshot holds
  the complete list of the inputs of the agent. The runtime removes the
  entity of each input that left the list, and after a connect each input
  entity that no agent lists. A snapshot without the field ``inputs``
  changes no input entity: the runtime keeps the last list. A change of an
  input entity in HA sends the command ``input``. Since revision 20 an input
  can name a managed device, as an output does.
- Managed devices (link revision 6, TASK-137): each snapshot with
  ``outputs`` also holds the complete list ``devices``. The runtime keeps
  one HA device for each, below the agent device (``via_device``), and
  puts each output that names it on it. An output that names no listed
  device stays on the agent device. The runtime first moves the output
  entities to their devices, and only then removes the devices that left
  the list: HA removes the entities of a removed device. A snapshot without
  ``outputs`` changes no device. A snapshot with ``outputs`` but without
  ``devices`` (an app before revision 6) has no managed device, so the
  outputs go back to the agent device.

  The suggested area of a device is an HA area ID or name. The runtime
  sets it only when it creates the device, so a later change in HA wins.
  An unknown area is ignored: the text of an agent never creates an area.
- Spent budgets (link revision 5, TASK-131): each snapshot lists the spent
  daily budgets that stop the calls of the agent. The runtime raises one
  repair issue for each agent with a spent budget of its own, and one
  repair issue for the installation while a snapshot reports the spent
  installation budget. Both are notifications only (severity warning).
  An empty list removes the issue of the agent, and the installation issue
  when no other snapshot reports it. A snapshot without the field changes
  no budget issue.
- Approval delivery (link revision 7, TASK-138): the ``hello`` field and
  the message ``approval_delivery`` list the reasons why an approval
  notification did not reach an approver. A non-empty list raises one
  repair issue for the installation (severity error). An empty list
  removes it. A ``hello`` without the field changes no issue. The issue
  shows each problem as code text: a device name is text of a phone, and
  HA shows the issue as Markdown.
- Shadow outputs (link revision 8, TASK-150): the snapshot of a code agent
  in shadow mode holds its outputs and devices as in live mode. The
  outputs are the agent's own entities, so a switch between live and
  shadow mode removes no entity. The revision adds no field: the runtime
  applies each snapshot the same way. An app before revision 8 sends empty
  lists for a shadow agent, and the runtime removes the entities then.
- Output attributes (link revision 9, TASK-152): each output can have the
  field ``attributes``, an object. Since revision 17 (TASK-253) each value
  is a JSON value, lists and objects too. The output entity shows it as its
  extra state attributes. An app before revision 9 sends no field: the
  entity then has no extra attributes.
- Spend comparison (link revision 25, TASK-293.12): the ``hello`` field and
  the message ``spend`` say that OpenRouter reports a higher spend of a day than
  the app recorded. ``differs`` true raises one repair issue
  (``spend_difference``) with both numbers, false removes it, and ``null``
  changes nothing.
- Credit balance (link revision 12, TASK-186): the ``hello`` field and
  the message ``credit`` hold the low state of the OpenRouter credit
  balance. ``low`` true raises one repair issue for the installation
  (severity warning). ``low`` false removes it, for example after a
  top-up. ``low`` null (no read yet) and a ``hello`` without the field
  change no issue.
- Database size (link revision 13, TASK-219): the ``hello`` field and the
  message ``database`` hold the used size of the app database. ``large``
  true raises one repair issue for the installation (severity warning).
  ``large`` false removes it. ``large`` null (no read yet) and a ``hello``
  without the field change no issue.
- Installation budgets (link revision 14, TASK-208.6): the ``hello`` field
  and the message ``installation_budgets`` list the spent budgets of the
  harnesses (scope ``installation``, with ``harness``). Each item raises
  one repair issue (severity warning). The scope ``no_agent`` of revision
  14 is gone (revision 15, TASK-231.6): the runtime ignores such an item
  and removes the issue of an older integration. An item that leaves
  the list removes its issue. With the list (in the ``hello``
  or a message), the runtime ignores the installation items of the
  snapshots, and removes the single installation issue of an older app. A
  ``hello`` without the field keeps the behaviour of revision 5 until the
  next message.
- Repository size (link revision 14, TASK-66.21): the snapshot field
  ``repo_size`` of a code agent is an object while its git directory is
  above the warning limit, else null. An object raises one repair issue
  for the agent (severity warning), null removes it. A snapshot without
  the field changes no issue.
- Radio tap (link revision 18, TASK-254.1): the ``hello`` field and the
  message ``radio`` hold the settings of the radio tap (``radio.py``). The
  runtime starts, changes or stops the tap with them. A ``hello`` without
  the field stops it, and so does a link drop: the app sends the settings
  again after each connect.
- More kinds (link revision 21, TASK-272): more platforms and options of the
  outputs and inputs. An item with a new platform under an old key is a new
  item: the runtime removes the old entity. The message ``output_event`` fires
  the entity of an event output (``events.py``). A snapshot never fires.
- Light inputs (link revision 22, TASK-275): the platform ``light``.
- State writes (TASK-179): a dispatcher signal is an HA event inside one
  process that the runtime sends to its entities. The signal
  ``signal_agents`` tells the platforms to add the entities of new agents,
  outputs and inputs. The signal ``signal_agent`` goes only to the entities
  of one agent. Each entity writes its state only when the snapshot data
  that it reads changed. A link change writes each entity. The runtime
  indexes the outputs, inputs and managed devices of each snapshot once,
  so that an entity finds its item without a scan and without a copy.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, TypedDict

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .config_link import ConfigFilesLink
from .const import (
    COMMAND_TIMEOUT,
    CONFIG_FILES,
    CREDIT,
    DATABASE,
    DEVICE_MODEL,
    DOMAIN,
    EVENT_RESULT,
    IMAGE_TIMEOUT,
    INPUTS_REVISION,
    INSTALLATION_BUDGETS,
    ISSUE_AGENT_BUDGET,
    ISSUE_ANOTHER_APP,
    ISSUE_APPROVAL_DELIVERY,
    ISSUE_BLOCKED,
    ISSUE_DATABASE_SIZE,
    ISSUE_HARNESS_BUDGET,
    ISSUE_INSTALLATION_BUDGET,
    ISSUE_LOW_CREDIT,
    ISSUE_NO_AGENT_BUDGET,
    ISSUE_REPO_SIZE,
    ISSUE_SPEND_DIFFERENCE,
    LAST_REPORTED,
    MANUFACTURER,
    MAX_DELIVERY_PROBLEMS,
    MAX_PROBLEM_CHARS,
    OUTPUTS_REVISION,
    RADIO,
    RADIO_REVISION,
    REPO_SIZE,
    SPEND,
    TRANSPORT_GRACE,
    signal_agent,
    signal_agents,
    signal_connection,
)
from .events import EventInbox
from .last_reported import answer_last_reported
from .link import LinkClient, LinkError
from .radio import RadioTap, tap_settings
from .values import text, web_url

_LOGGER = logging.getLogger(__name__)

type Agent = dict[str, Any]

# The HA platforms of the managed outputs and inputs. ``fan`` and ``todo``
# are in both lists: the unique ID tells an output from an input.
OUTPUT_PLATFORMS = (
    "sensor",
    "binary_sensor",
    "fan",
    "todo",
    "event",
    "device_tracker",
    "image",
)
INPUT_PLATFORMS = (
    "button",
    "select",
    "number",
    "text",
    "switch",
    "date",
    "time",
    "datetime",
    "climate",
    "fan",
    "light",
    "todo",
)

OUTPUT_PART = "output_"
INPUT_PART = "input_"


def output_unique_id(agent_id: str, key: str) -> str:
    """The unique ID of a managed output entity."""
    return f"{agent_id}_output_{key}"


DEVICE_PART = "_device_"


def device_identifier(agent_id: str, key: str) -> str:
    """The device registry identifier of a managed device (TASK-137)."""
    return f"{agent_id}{DEVICE_PART}{key}"


def item_part(unique_id: str) -> str:
    """The part of an entity unique ID after the agent ID. An agent ID has no
    underscore, and a key can hold ``_output_`` or ``_input_``, so only the
    start of this part tells an output from an input."""
    return unique_id.partition("_")[2]


def device_fields(item: Mapping[str, Any]) -> DeviceFields:
    """The registry fields of a managed device, except its name.

    The runtime and the entities give HA the same fields, so that they never
    flip. A field that the agent does not set is ``None``, so that HA clears
    the old text. An app before revision 21 sends only ``model``.
    """
    return {
        "manufacturer": text(item.get("manufacturer")) or MANUFACTURER,
        "model": text(item.get("model")) or DEVICE_MODEL,
        "model_id": text(item.get("model_id")),
        "sw_version": text(item.get("sw_version")),
        "hw_version": text(item.get("hw_version")),
        "serial_number": text(item.get("serial_number")),
        "configuration_url": web_url(item.get("configuration_url")),
    }


def agent_of(ident: str) -> str:
    """The agent ID of an agent device or a managed device identifier. An
    agent ID is 32 hex characters, so it never holds ``_device_``."""
    return ident.split(DEVICE_PART, 1)[0]


type Item = Mapping[str, Any]


class DeviceFields(TypedDict):
    """The device registry fields that an agent can set."""

    manufacturer: str
    model: str
    model_id: str | None
    sw_version: str | None
    hw_version: str | None
    serial_number: str | None
    configuration_url: str | None


@dataclass(frozen=True, slots=True)
class AgentIndex:
    """The outputs, inputs and managed devices of one agent snapshot, by key
    (TASK-179).

    The runtime builds it once per snapshot, so that a property read of an
    entity finds its item without a scan and without a copy. The values are
    the mappings of the snapshot: no reader may change them.

    ``devices`` is ``None`` when the snapshot changes no device.
    """

    outputs: Mapping[str, Item]
    inputs: Mapping[str, Item]
    devices: Mapping[str, Item] | None


def _by_key(items: Any) -> dict[str, Item]:
    """The mappings of ``items`` by their text key. The first item of a key
    wins."""
    found: dict[str, Item] = {}
    for item in items if isinstance(items, list) else ():
        if isinstance(item, Mapping):
            key = item.get("key")
            if isinstance(key, str):
                found.setdefault(key, item)
    return found


def index_agent(agent: Mapping[str, Any]) -> AgentIndex:
    """The index of one agent snapshot."""
    devices = agent.get("devices")
    return AgentIndex(
        outputs=_by_key(agent.get("outputs")),
        inputs=_by_key(agent.get("inputs")),
        devices=_by_key(devices) if isinstance(devices, list) else None,
    )


EMPTY_INDEX = AgentIndex(outputs={}, inputs={}, devices=None)


def output_device(devices: Mapping[str, Item] | None, output: Item) -> str | None:
    """The key of the managed device of an output or an input, or ``None`` for
    the agent device: an item that names no listed device stays there.
    ``devices`` is the device index of the agent snapshot."""
    key = output.get("device")
    return key if isinstance(key, str) and key in (devices or {}) else None


def output_ids(agent: Mapping[str, Any]) -> set[tuple[str, str]] | None:
    """The (platform, unique ID) of each managed output of the agent, or
    ``None`` if the snapshot has no output list (an app of revision 1)."""
    outputs = agent.get("outputs")
    if not isinstance(outputs, list):
        return None
    agent_id = str(agent["id"])
    return {
        (str(o.get("platform")), output_unique_id(agent_id, str(o.get("key"))))
        for o in outputs
        if isinstance(o, Mapping)
    }


def input_unique_id(agent_id: str, key: str) -> str:
    """The unique ID of a managed input entity."""
    return f"{agent_id}_input_{key}"


def input_ids(agent: Mapping[str, Any]) -> set[tuple[str, str]] | None:
    """The (platform, unique ID) of each managed input of the agent, or
    ``None`` if the snapshot has no input list (an app before revision 4,
    or an app that could not read the inputs)."""
    inputs = agent.get("inputs")
    if not isinstance(inputs, list):
        return None
    agent_id = str(agent["id"])
    return {
        (str(i.get("platform")), input_unique_id(agent_id, str(i.get("key"))))
        for i in inputs
        if isinstance(i, Mapping)
    }


def issue_id(entry_id: str, agent_id: str) -> str:
    """The ID of the repair issue of a blocked code agent."""
    return f"{ISSUE_BLOCKED}_{entry_id}_{agent_id}"


def budget_issue_id(entry_id: str, agent_id: str) -> str:
    """The ID of the repair issue of a spent agent budget (TASK-131)."""
    return f"{ISSUE_AGENT_BUDGET}_{entry_id}_{agent_id}"


def installation_issue_id(entry_id: str) -> str:
    """The ID of the repair issue of the spent installation budget."""
    return f"{ISSUE_INSTALLATION_BUDGET}_{entry_id}"


def harness_issue_id(entry_id: str, harness: str) -> str:
    """The ID of the repair issue of a spent harness budget (TASK-208.6)."""
    return f"{ISSUE_HARNESS_BUDGET}_{entry_id}_{harness}"


def no_agent_issue_id(entry_id: str) -> str:
    """The ID of the repair issue of the budget of the calls of no agent
    (TASK-208.6). Only an older integration raised it."""
    return f"{ISSUE_NO_AGENT_BUDGET}_{entry_id}"


def repo_issue_id(entry_id: str, agent_id: str) -> str:
    """The ID of the repair issue of a large agent repository (TASK-66.21)."""
    return f"{ISSUE_REPO_SIZE}_{entry_id}_{agent_id}"


def delivery_issue_id(entry_id: str) -> str:
    """The ID of the repair issue of the approval delivery (TASK-138)."""
    return f"{ISSUE_APPROVAL_DELIVERY}_{entry_id}"


def credit_issue_id(entry_id: str) -> str:
    """The ID of the repair issue of a low credit balance (TASK-186)."""
    return f"{ISSUE_LOW_CREDIT}_{entry_id}"


def spend_issue_id(entry_id: str) -> str:
    """The ID of the repair issue of a spend that differs (TASK-293.12)."""
    return f"{ISSUE_SPEND_DIFFERENCE}_{entry_id}"


def another_app_issue_id(entry_id: str) -> str:
    """The ID of the repair issue of another app at the address (TASK-293.15)."""
    return f"{ISSUE_ANOTHER_APP}_{entry_id}"


def database_issue_id(entry_id: str) -> str:
    """The ID of the repair issue of a large database (TASK-219)."""
    return f"{ISSUE_DATABASE_SIZE}_{entry_id}"


def issue_prefixes(entry_id: str) -> tuple[str, ...]:
    """The ID prefixes of all repair issues of a config entry."""
    return (
        issue_id(entry_id, ""),
        budget_issue_id(entry_id, ""),
        installation_issue_id(entry_id),
        harness_issue_id(entry_id, ""),
        no_agent_issue_id(entry_id),
        repo_issue_id(entry_id, ""),
        delivery_issue_id(entry_id),
        credit_issue_id(entry_id),
        spend_issue_id(entry_id),
        another_app_issue_id(entry_id),
        database_issue_id(entry_id),
    )


def problem_lines(problems: list[Any]) -> str:
    """The problems as a Markdown list of code text. A problem loses its
    backticks and line breaks, so that it cannot leave the code text."""
    lines = []
    for problem in problems[:MAX_DELIVERY_PROBLEMS]:
        text = " ".join(str(problem)[:MAX_PROBLEM_CHARS].replace("`", "'").split())
        lines.append(f"- `{text}`")
    if len(problems) > MAX_DELIVERY_PROBLEMS:
        lines.append(f"- {len(problems) - MAX_DELIVERY_PROBLEMS} more")
    return "\n".join(lines)


def spent_budget(agent: Mapping[str, Any], scope: str) -> dict[str, Any] | None:
    """The spent budget of ``scope`` in the snapshot, or ``None``. For the
    scope ``agent``, only the budget of the agent itself counts."""
    for item in agent.get("budgets") or ():
        if not isinstance(item, Mapping) or item.get("scope") != scope:
            continue
        if scope == "agent" and item.get("agent_id", agent.get("id")) != agent.get(
            "id"
        ):
            continue
        return dict(item)
    return None


def _usd(value: Any) -> str:
    try:
        return f"{float(value):.2f}"
    except TypeError, ValueError:
        return "?"


def _mib(value: Any) -> str:
    """A size in MiB for the issue text."""
    try:
        return f"{float(value):.0f}"
    except TypeError, ValueError:
        return "?"


def _reset_time(value: Any) -> str:
    """The local time of the next budget day, for the issue text."""
    moment = dt_util.parse_datetime(str(value)) if value else None
    if moment is None:
        return "?"
    return dt_util.as_local(moment).strftime("%Y-%m-%d %H:%M")


# The characters between a removed prefix and the rest of a name.
NAME_SEPARATORS = " \t-\u2013\u2014:,.|/"

# The entity registry option (domain ``hagent``) that marks an output entity
# that the one-time rename to the clean entity ID checked (TASK-154).
NAMES_CLEANED = "names_cleaned"


def clean_name(name: str, prefixes: Iterable[str | None]) -> str:
    """``name`` without each leading prefix in ``prefixes`` (TASK-154).

    A prefix matches without regard to case, and only as whole words. The
    longest prefix goes first, and the removal repeats until no prefix
    matches. The result is never empty: a name that is only a prefix stays.
    """
    result = name.strip()
    found = sorted(
        {p.strip() for p in prefixes if p and p.strip()}, key=len, reverse=True
    )
    changed = True
    while changed:
        changed = False
        for prefix in found:
            size = len(prefix)
            if (
                len(result) > size
                and result[:size].casefold() == prefix.casefold()
                and (result[size].isspace() or result[size] in NAME_SEPARATORS)
            ):
                rest = result[size:].lstrip(NAME_SEPARATORS)
                if rest:
                    result = rest
                    changed = True
                    break
    return result


def device_version(agent: Mapping[str, Any]) -> str:
    """The ``sw_version`` of an agent device: the definition version."""
    return f"definition {agent.get('version')}"


class HagentRuntime:
    """The link and the agent list of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
        self.hass = hass
        self.entry = entry
        self.agents: dict[str, Agent] = {}
        self.client: LinkClient | None = None
        # The radio tap (TASK-254.1). The set-up of the entry creates it.
        self.radio: RadioTap | None = None
        self.installation_id: str | None = entry.unique_id
        self.revision = 1
        # True after a ``hello`` with the field ``installation_budgets``
        # (revision 14, TASK-208.6): that list, not the snapshots, gives the
        # installation budget issues.
        self.installation_list = False
        # Agent IDs that each platform added entities for.
        self.added: dict[str, set[str]] = {}
        # The index of the last snapshot of each agent, with that snapshot.
        # The cache holds the snapshot, so its identity stays unique.
        self._indexes: dict[str, tuple[Mapping[str, Any], AgentIndex]] = {}
        # The lists (``outputs``, ``inputs``) that the app sent on this
        # connection, by agent. See ``current``.
        self._sent: set[tuple[str, str]] = set()
        self.events = EventInbox(self)
        self.config_files = ConfigFilesLink(self)
        # The read of the true ``last_reported`` that runs now (TASK-303).
        self._reported: asyncio.Task[None] | None = None

    # ------------------------------------------------------------ state

    @property
    def connected(self) -> bool:
        """True while the link to the app is open."""
        return self.client is not None and self.client.connected

    @property
    def hub_identifier(self) -> tuple[str, str]:
        """The device registry identifier of the hagent device."""
        return (DOMAIN, f"app_{self.entry.entry_id}")

    def tracked(self, platform: str) -> set[str]:
        """The agent IDs that ``platform`` added entities for."""
        return self.added.setdefault(platform, set())

    def index(self, agent: Mapping[str, Any]) -> AgentIndex:
        """The index of the snapshot ``agent``. The runtime builds it once
        per snapshot (TASK-179)."""
        agent_id = agent.get("id")
        if agent_id is None:
            return EMPTY_INDEX
        key = str(agent_id)
        cached = self._indexes.get(key)
        if cached is not None and cached[0] is agent:
            return cached[1]
        index = index_agent(agent)
        self._indexes[key] = (agent, index)
        return index

    def current(self, agent_id: str, items: str) -> bool:
        """True if the app sent the list ``items`` of the agent on this
        connection. Until then, the runtime can hold a list from before the
        connection (``_keep_outputs``). It keeps the entities, but its values
        can be old, so the entities are not available."""
        return (agent_id, items) in self._sent

    def _note_lists(self, agent: Mapping[str, Any]) -> None:
        """Note the lists that a message of the app holds."""
        agent_id = str(agent["id"])
        self._sent |= {(agent_id, i) for i in ("outputs", "inputs") if i in agent}

    def event_output(self, agent_id: Any, key: Any) -> str | None:
        """The unique ID of an event output that the snapshot of the agent
        lists, or ``None``."""
        if not isinstance(agent_id, str) or not isinstance(key, str):
            return None
        found = self.index(self.agents.get(agent_id, {})).outputs.get(key)
        if found is None or found.get("platform") != "event":
            return None
        return output_unique_id(agent_id, key)

    @callback
    def _signal_agent(self, agent_id: str) -> None:
        """Tell the entities of one agent that its snapshot changed."""
        async_dispatcher_send(
            self.hass, signal_agent(self.entry.entry_id, agent_id), agent_id
        )

    # -------------------------------------------------------- callbacks

    @callback
    def on_connection(self, connected: bool) -> None:
        """The link opened or closed, or it stays down for a new reason."""
        ident = another_app_issue_id(self.entry.entry_id)
        ir.async_delete_issue(self.hass, DOMAIN, ident)
        if not connected and self.radio is not None:
            self.radio.apply(None)
        if not connected:
            self.events.drop()
            self._stop_reported()
        async_dispatcher_send(
            self.hass, signal_connection(self.entry.entry_id), connected
        )

    @callback
    def on_refused(self) -> None:
        """The app refused the secret: HA asks the user for the new one. HA keeps
        one flow for each entry."""
        self.entry.async_start_reauth(self.hass)

    @callback
    def on_another_app(self) -> None:
        """Another installation answers. It took the secret, so a new secret does
        not help. Nothing changes until the user removes the entry."""
        self._end_reauth()
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            another_app_issue_id(self.entry.entry_id),
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_ANOTHER_APP,
            translation_placeholders={
                "host": str(self.entry.data[CONF_HOST]),
                "port": str(self.entry.data[CONF_PORT]),
            },
        )

    def _end_reauth(self) -> None:
        """End the flow that asks for the secret: the app took the old one."""
        for flow in list(self.entry.async_get_active_flows(self.hass, {SOURCE_REAUTH})):
            self.hass.config_entries.flow.async_abort(flow["flow_id"])

    @callback
    def on_hello(self, hello: Mapping[str, Any]) -> None:
        """Replace the agent list with the full list from the app."""
        self._end_reauth()
        self.installation_id = str(hello.get("installation_id") or "") or None
        revision = hello.get("revision")
        self.revision = revision if isinstance(revision, int) else 1
        installation = hello.get(INSTALLATION_BUDGETS)
        self.installation_list = isinstance(installation, list)
        agents = {str(a["id"]): dict(a) for a in hello.get("agents") or []}
        self._sent = set()
        for agent_id, agent in agents.items():
            self._note_lists(agent)
            self._keep_outputs(self.agents.get(agent_id), agent)
            self._keep_inputs(self.agents.get(agent_id), agent)
        # The new list first: each registry change below can write an entity,
        # and the entities are available from here on.
        before, self.agents = self.agents, agents
        for agent_id in set(before) - set(agents):
            self._forget(agent_id)
        for agent_id, agent in agents.items():
            # Also for an agent that this run did not know: Assist can go off
            # while the entry is not loaded.
            if not agent.get("assist"):
                self._remove_conversation(agent_id)
        self._remove_stale_devices()
        self._remove_stale_outputs()
        self._remove_stale_inputs()
        self._remove_stale_issues()
        for agent_id, agent in agents.items():
            # The entities write the new values with their context before the
            # devices change: a new name of a device also writes its entities.
            self._signal_agent(agent_id)
            self._update_device(agent)
            self._sync_devices(agent)
            self._sync_issue(agent)
            self._sync_budget_issue(agent)
            self._sync_repo_issue(agent)
        self._sync_installation_issue()
        if isinstance(installation, list):
            self._sync_installation_budgets(installation)
        problems = hello.get(ISSUE_APPROVAL_DELIVERY)
        if isinstance(problems, list):
            self._sync_delivery_issue(problems)
        self._sync_state_issues(hello)
        if self.radio is not None:
            # An app before revision 18 knows no radio tap: keep it off.
            self.radio.apply(
                tap_settings(hello.get(RADIO))
                if self.revision >= RADIO_REVISION
                else None
            )
        self.config_files.tell()
        async_dispatcher_send(self.hass, signal_agents(self.entry.entry_id))
        for agent_id in agents:
            self._signal_agent(agent_id)
        for agent in agents.values():
            self._clean_output_ids(agent)

    @callback
    def on_message(self, msg: Mapping[str, Any]) -> None:
        """Handle an ``agent``, ``agent_removed``, ``output_event``, ``result``,
        ``approval_delivery``, ``credit``, ``spend``, ``database``,
        ``installation_budgets`` or ``radio`` message."""
        kind = msg.get("type")
        if kind == "agent":
            agent = dict(msg["agent"])
            agent_id = str(agent["id"])
            old = self.agents.get(agent_id)
            if old is not None and old.get("assist") and not agent.get("assist"):
                self._remove_conversation(agent_id)
            self._note_lists(agent)
            self._keep_outputs(old, agent)
            self._keep_inputs(old, agent)
            self.agents[agent_id] = agent
            if old is not None:
                self._remove_gone_outputs(old, agent)
                self._remove_gone_inputs(old, agent)
            # Before the devices change, as in ``on_hello``.
            self._signal_agent(agent_id)
            self._update_device(agent)
            self._sync_devices(agent)
            self._sync_issue(agent)
            self._sync_budget_issue(agent)
            self._sync_repo_issue(agent)
            self._sync_installation_issue()
            async_dispatcher_send(self.hass, signal_agents(self.entry.entry_id))
            self._signal_agent(agent_id)
            self._clean_output_ids(agent)
        elif kind == "agent_removed":
            agent_id = str(msg["agent_id"])
            self.agents.pop(agent_id, None)
            self._forget(agent_id)
            self._sync_installation_issue()
            async_dispatcher_send(self.hass, signal_agents(self.entry.entry_id))
            self._signal_agent(agent_id)
        elif kind == "output_event":
            self.events.receive(msg)
        elif kind in (CONFIG_FILES, LAST_REPORTED):
            self._question(msg)
        elif kind == "result" and not msg.get("delivered"):
            self.hass.bus.async_fire(EVENT_RESULT, dict(msg.get("result") or {}))
        elif kind == ISSUE_APPROVAL_DELIVERY and isinstance(msg.get("problems"), list):
            self._sync_delivery_issue(msg["problems"])
        elif kind in (CREDIT, SPEND, DATABASE):
            self._sync_state_issues(msg)
        elif kind == RADIO and self.radio is not None:
            if self.revision >= RADIO_REVISION:
                self.radio.apply(tap_settings(msg.get(RADIO)))
        elif kind == INSTALLATION_BUDGETS and isinstance(
            msg.get(INSTALLATION_BUDGETS), list
        ):
            # The app gives the list now, also after a hello without it
            # (review S2): the single installation issue of the snapshots
            # goes.
            self.installation_list = True
            self._sync_installation_issue()
            self._sync_installation_budgets(msg[INSTALLATION_BUDGETS])

    @callback
    def _question(self, msg: Mapping[str, Any]) -> None:
        """Answer a question of the app. The link goes on during the work."""
        if msg["type"] == CONFIG_FILES:
            self.config_files.receive(msg)
        elif text(msg.get("id")) is not None:
            # One read at a time. The app asks again only when it waits no more
            # for the old answer. The unload of the entry ends the task too.
            self._stop_reported()
            self._reported = self.entry.async_create_background_task(
                self.hass, self._tell_reported(msg), "hagent last reported"
            )

    @callback
    def _stop_reported(self) -> None:
        """End the read that runs: its answer is for no one."""
        if self._reported is not None:
            self._reported.cancel()
            self._reported = None

    async def _tell_reported(self, msg: Mapping[str, Any]) -> None:
        """Send the true ``last_reported`` times (TASK-303)."""
        if self.client is not None:
            with contextlib.suppress(LinkError):
                await answer_last_reported(self.hass, msg, self.client.send)

    def _keep_outputs(self, old: Agent | None, new: dict[str, Any]) -> None:
        """Keep the last output list if an app of revision 2 left it out,
        with the last device list. An output list without a device list (an
        app before revision 6) has no managed device."""
        if (
            self.revision >= OUTPUTS_REVISION
            and "outputs" not in new
            and old is not None
            and "outputs" in old
        ):
            new["outputs"] = old["outputs"]
            if "devices" in old:
                new["devices"] = old["devices"]
        elif "outputs" in new and "devices" not in new:
            new["devices"] = []

    def _keep_inputs(self, old: Agent | None, new: dict[str, Any]) -> None:
        """Keep the last input list if an app of revision 4 left it out."""
        if (
            self.revision >= INPUTS_REVISION
            and "inputs" not in new
            and old is not None
            and "inputs" in old
        ):
            new["inputs"] = old["inputs"]

    # ---------------------------------------------------------- registry

    def own_entity(self, platform: str, unique_id: str) -> er.RegistryEntry | None:
        """The registry entry of an entity of this config entry, or ``None``.

        A unique ID holds the agent ID, not the installation. Two installs can
        have the same agent IDs: one is then a copy of the other (a restore
        with ``--new-identity``). HA gives the entity to the entry that added
        it first, and the other entry must not change it.
        """
        found = self._registered(platform, unique_id)
        if found is None or found.config_entry_id != self.entry.entry_id:
            return None
        return found

    def is_foreign(self, platform: str, unique_id: str) -> bool:
        """True if the entity belongs to another config entry. HA would give it
        to this entry when it has no live state, for example when a person
        disabled it or while the other entry is not loaded."""
        found = self._registered(platform, unique_id)
        return found is not None and found.config_entry_id not in {
            None,
            self.entry.entry_id,
        }

    def _registered(self, platform: str, unique_id: str) -> er.RegistryEntry | None:
        entities = er.async_get(self.hass)
        entity_id = entities.async_get_entity_id(platform, DOMAIN, unique_id)
        return None if entity_id is None else entities.async_get(entity_id)

    def _remove_entity(self, platform: str, unique_id: str) -> None:
        found = self.own_entity(platform, unique_id)
        if found is not None:
            er.async_get(self.hass).async_remove(found.entity_id)

    def _forget(self, agent_id: str) -> None:
        """Remove the device of ``agent_id``, all its entities and its
        repair issue."""
        ir.async_delete_issue(
            self.hass, DOMAIN, issue_id(self.entry.entry_id, agent_id)
        )
        ir.async_delete_issue(
            self.hass, DOMAIN, budget_issue_id(self.entry.entry_id, agent_id)
        )
        ir.async_delete_issue(
            self.hass, DOMAIN, repo_issue_id(self.entry.entry_id, agent_id)
        )
        self._indexes.pop(agent_id, None)
        self._sent -= {(agent_id, "outputs"), (agent_id, "inputs")}
        for ids in self.added.values():
            ids.discard(agent_id)
            prefixes = (output_unique_id(agent_id, ""), input_unique_id(agent_id, ""))
            ids.difference_update({i for i in ids if i.startswith(prefixes)})
        devices = dr.async_get(self.hass)
        # The managed devices of the agent first: their via device goes next.
        for managed in dr.async_entries_for_config_entry(devices, self.entry.entry_id):
            if any(
                domain == DOMAIN and ident.startswith(agent_id + DEVICE_PART)
                for domain, ident in managed.identifiers
            ):
                devices.async_remove_device(managed.id)
        device = devices.async_get_device_by_identifier(
            (DOMAIN, agent_id), self.entry.entry_id
        )
        if device is not None:
            devices.async_remove_device(device.id)

    def _sync_issue(self, agent: Agent) -> None:
        """Raise or remove the repair issue of a code agent with failures
        that it did not fix (a notification only, TASK-82.4)."""
        blocked = agent.get("blocked")
        if not isinstance(blocked, list):
            return  # An older app, or a pipeline agent.
        agent_id = str(agent["id"])
        ident = issue_id(self.entry.entry_id, agent_id)
        if not blocked:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        # Agent code controls the fingerprint texts, and HA shows the issue
        # as Markdown, so the issue shows only their count. The hagent app
        # shows the texts.
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_BLOCKED,
            translation_placeholders={
                "agent": str(agent.get("name") or agent_id),
                "count": str(len(blocked)),
            },
        )

    def _sync_budget_issue(self, agent: Agent) -> None:
        """Raise or remove the repair issue of the spent budget of the agent
        itself (TASK-131, a notification only)."""
        if not isinstance(agent.get("budgets"), list):
            return  # An older app, or the app could not read the budgets.
        agent_id = str(agent["id"])
        ident = budget_issue_id(self.entry.entry_id, agent_id)
        spent = spent_budget(agent, "agent")
        if spent is None:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_AGENT_BUDGET,
            translation_placeholders={
                "agent": str(agent.get("name") or agent_id),
                "budget": _usd(spent.get("budget_usd")),
                "spent": _usd(spent.get("spent_usd")),
                "resets": _reset_time(spent.get("resets_at")),
            },
        )

    def _sync_installation_issue(self) -> None:
        """Raise the repair issue of the spent installation budget while a
        snapshot reports it, and remove it when the snapshots with the
        field ``budgets`` report none (TASK-131). After a ``hello`` with
        ``installation_budgets`` (TASK-208.6), that list gives the issues
        and this issue goes."""
        ident = installation_issue_id(self.entry.entry_id)
        if self.installation_list:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        known = [a for a in self.agents.values() if isinstance(a.get("budgets"), list)]
        if not known:
            if not self.agents:
                ir.async_delete_issue(self.hass, DOMAIN, ident)
            return  # An older app: no change.
        spent = next(
            (s for a in known if (s := spent_budget(a, "installation")) is not None),
            None,
        )
        if spent is None:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_INSTALLATION_BUDGET,
            translation_placeholders={
                "budget": _usd(spent.get("budget_usd")),
                "spent": _usd(spent.get("spent_usd")),
                "resets": _reset_time(spent.get("resets_at")),
            },
        )

    def _sync_installation_budgets(self, items: list[Any]) -> None:
        """Raise one repair issue for each spent harness budget, and remove
        the issues of the budgets that are not in ``items`` (TASK-208.6)."""
        entry_id = self.entry.entry_id
        wanted: set[str] = set()
        for item in items:
            if not isinstance(item, Mapping):
                continue
            scope = item.get("scope")
            harness = item.get("harness")
            placeholders = {
                "budget": _usd(item.get("budget_usd")),
                "spent": _usd(item.get("spent_usd")),
                "resets": _reset_time(item.get("resets_at")),
            }
            if scope != "installation" or not isinstance(harness, str) or not harness:
                continue
            ident = harness_issue_id(entry_id, harness)
            placeholders["harness"] = harness
            wanted.add(ident)
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ident,
                is_fixable=False,
                is_persistent=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_HARNESS_BUDGET,
                translation_placeholders=placeholders,
            )
        prefix = harness_issue_id(entry_id, "")
        gone = no_agent_issue_id(entry_id)
        for domain, ident in list(ir.async_get(self.hass).issues):
            if domain != DOMAIN or ident in wanted:
                continue
            if ident.startswith(prefix) or ident == gone:
                ir.async_delete_issue(self.hass, DOMAIN, ident)

    def _sync_repo_issue(self, agent: Agent) -> None:
        """Raise or remove the repair issue of a code agent whose git
        directory is above the warning limit (TASK-66.21)."""
        if REPO_SIZE not in agent:
            return  # An older app, a pipeline agent or no measure yet.
        agent_id = str(agent["id"])
        ident = repo_issue_id(self.entry.entry_id, agent_id)
        size = agent[REPO_SIZE]
        if not isinstance(size, Mapping):
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_REPO_SIZE,
            translation_placeholders={
                "agent": str(agent.get("name") or agent_id),
                "size": _mib(size.get("git_mb")),
                "limit": _mib(size.get("warning_mb")),
            },
        )

    def _sync_delivery_issue(self, problems: list[Any]) -> None:
        """Raise the repair issue of the approval delivery while the app
        reports a problem, and remove it on an empty list (TASK-138)."""
        ident = delivery_issue_id(self.entry.entry_id)
        if not problems:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_APPROVAL_DELIVERY,
            translation_placeholders={
                "count": str(len(problems)),
                "problems": problem_lines(problems),
            },
        )

    def _sync_credit_issue(self, credit: Mapping[str, Any]) -> None:
        """Raise the repair issue of a low credit balance while the app
        reports ``low`` true, and remove it on ``low`` false, for example
        after a top-up (TASK-186). Another value (``null``: the app has not
        read the balance yet) changes no issue."""
        ident = credit_issue_id(self.entry.entry_id)
        low = credit.get("low")
        if low is False:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        if low is not True:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_LOW_CREDIT,
            translation_placeholders={
                "balance": _usd(credit.get("balance_usd")),
                "threshold": _usd(credit.get("threshold_usd")),
            },
        )

    def _sync_state_issues(self, data: Mapping[str, Any]) -> None:
        """Sync the repair issue of each state object in ``data``: the ``hello`` can
        have each one, and a message has the one of its type."""
        for name, sync in (
            (CREDIT, self._sync_credit_issue),
            (SPEND, self._sync_spend_issue),
            (DATABASE, self._sync_database_issue),
        ):
            state = data.get(name)
            if isinstance(state, Mapping):
                sync(state)

    def _sync_spend_issue(self, spend: Mapping[str, Any]) -> None:
        """Raise the repair issue of a provider spend above the recorded spend while
        the app reports ``differs`` true, and remove it on ``differs`` false
        (TASK-293.12). Another value (``null``: the app has not read the spend yet)
        changes no issue."""
        ident = spend_issue_id(self.entry.entry_id)
        differs = spend.get("differs")
        if differs is False:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        if differs is not True:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_SPEND_DIFFERENCE,
            translation_placeholders={
                "day": str(spend.get("day")),
                "provider": _usd(spend.get("provider_usd")),
                "recorded": _usd(spend.get("recorded_usd")),
                "threshold": _usd(spend.get("threshold_usd")),
            },
        )

    def _sync_database_issue(self, database: Mapping[str, Any]) -> None:
        """Raise the repair issue of a large database while the app reports
        ``large`` true, and remove it on ``large`` false (TASK-219). Another
        value (``null``: the app has not read the size yet) changes no
        issue."""
        ident = database_issue_id(self.entry.entry_id)
        large = database.get("large")
        if large is False:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        if large is not True:
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_DATABASE_SIZE,
            translation_placeholders={
                "used": _mib(database.get("used_mb")),
                "file": _mib(database.get("file_mb")),
                "threshold": _mib(database.get("threshold_mb")),
            },
        )

    def _remove_stale_issues(self) -> None:
        """Remove the repair issues of agents that the full list does not
        name."""
        prefixes = (
            issue_id(self.entry.entry_id, ""),
            budget_issue_id(self.entry.entry_id, ""),
            repo_issue_id(self.entry.entry_id, ""),
        )
        for domain, ident in list(ir.async_get(self.hass).issues):
            if domain != DOMAIN:
                continue
            for prefix in prefixes:
                if ident.startswith(prefix):
                    if ident.removeprefix(prefix) not in self.agents:
                        ir.async_delete_issue(self.hass, DOMAIN, ident)
                    break

    def _update_device(self, agent: Agent) -> None:
        """Give the agent device the current name and definition version.

        A name that the user set in HA (``name_by_user``) still wins.
        """
        devices = dr.async_get(self.hass)
        device = devices.async_get_device_by_identifier(
            (DOMAIN, str(agent["id"])), self.entry.entry_id
        )
        if device is None:
            return
        name = str(agent.get("name") or agent["id"])
        version = device_version(agent)
        if device.name != name or device.sw_version != version:
            devices.async_update_device(device.id, name=name, sw_version=version)

    def _agent_device(self, agent: Agent) -> dr.DeviceEntry:
        """The agent device, created if HA has none yet. The fields are the
        ones of the agent entities (``HagentAgentEntity``)."""
        return dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.entry.entry_id,
            identifiers={(DOMAIN, str(agent["id"]))},
            name=str(agent.get("name") or agent["id"]),
            manufacturer=MANUFACTURER,
            model="Agent",
            sw_version=device_version(agent),
        )

    def _area_id(self, value: Any) -> str | None:
        """The HA area of a suggested area: an area ID, else an area name.
        ``None`` for an unknown area: an agent never creates an area."""
        if not isinstance(value, str) or not value:
            return None
        areas = ar.async_get(self.hass)
        area = areas.async_get_area(value) or areas.async_get_area_by_name(value)
        return None if area is None else area.id

    def _sync_devices(self, agent: Agent) -> None:
        """Keep the managed devices of the agent in step with the snapshot
        (TASK-137): create and update each device, move each output and input
        entity to its device, then remove the devices that left the list."""
        wanted = self.index(agent).devices
        if wanted is None:
            return
        agent_id = str(agent["id"])
        devices = dr.async_get(self.hass)
        prefix = agent_id + DEVICE_PART
        current: dict[str, str] = {}
        for entry in dr.async_entries_for_config_entry(devices, self.entry.entry_id):
            for domain, name in entry.identifiers:
                if domain == DOMAIN and name.startswith(prefix):
                    current[name.removeprefix(prefix)] = entry.id
        if not wanted and not current:
            return  # No managed device: the entities stay on the agent device.
        parent = self._agent_device(agent)
        targets: dict[str | None, str] = {None: parent.id}
        for key, item in wanted.items():
            ident = (DOMAIN, device_identifier(agent_id, key))
            identifiers = {ident}
            existed = (
                devices.async_get_device_by_identifier(ident, self.entry.entry_id)
                is not None
            )
            device = devices.async_get_or_create(
                config_entry_id=self.entry.entry_id,
                identifiers=identifiers,
                name=self.managed_device_name(agent, key),
                via_device_id=parent.id,
                **device_fields(item),
            )
            area_id = self._area_id(item.get("suggested_area"))
            if not existed and device.area_id is None and area_id is not None:
                device = (
                    devices.async_update_device(device.id, area_id=area_id) or device
                )
            targets[key] = device.id
        self._move_entities(agent, targets)
        for key, device_id in current.items():
            if key not in wanted:
                devices.async_remove_device(device_id)

    # ------------------------------------------------------------ names

    def _area_name(self, area_id: str | None) -> str | None:
        if area_id is None:
            return None
        area = ar.async_get(self.hass).async_get_area(area_id)
        return None if area is None else area.name

    def _device_entry(self, agent_id: str, key: str | None) -> dr.DeviceEntry | None:
        """The agent device (``key`` ``None``) or a managed device."""
        ident = agent_id if key is None else device_identifier(agent_id, key)
        return dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, ident), self.entry.entry_id
        )

    def managed_device_name(self, agent: Mapping[str, Any], key: str) -> str:
        """The clean name of a managed device: the name from the agent
        without a leading name of the area of the device (TASK-154).

        The area is the HA area of the device. Before HA has the device, it
        is the suggested area, if HA knows it. Both ``_sync_devices`` and the
        output entities give this name, so that it never flips.
        """
        item = (self.index(agent).devices or {}).get(key, {})
        raw = str(item.get("name") or key)
        device = self._device_entry(str(agent["id"]), key)
        if device is not None:
            area_id = device.area_id
        else:
            area_id = self._area_id(item.get("suggested_area"))
        return clean_name(raw, [self._area_name(area_id)])

    def _output_names(
        self, agent: Mapping[str, Any], output: Mapping[str, Any], unique_id: str
    ) -> tuple[str | None, str, str, list[str | None]]:
        """The area name, the device name from the agent, the output name
        from the agent, and the prefixes to remove from the output name.
        ``output`` is an output or an input, and ``unique_id`` its unique ID."""
        agent_id = str(agent["id"])
        devices = self.index(agent).devices
        key = output_device(devices, output)
        device = self._device_entry(agent_id, key)
        if key is None:
            raw_device = str(agent.get("name") or agent_id)
            names: list[str | None] = [raw_device]
        else:
            item = (devices or {}).get(key, {})
            raw_device = str(item.get("name") or key)
            clean_device = self.managed_device_name(agent, key)
            names = [raw_device, clean_device]
            # A device without an HA area keeps the room in its name, so
            # the entity ID holds it once already.
            room = item.get("suggested_area")
            if isinstance(room, str) and clean_name(clean_device, [room]) != (
                clean_device
            ):
                names.append(room)
        area_id = None if device is None else device.area_id
        entry = self.own_entity(str(output.get("platform")), unique_id)
        if entry is not None and entry.area_id is not None:
            area_id = entry.area_id
        if device is not None:
            names += [device.name, device.name_by_user]
        area = self._area_name(area_id)
        raw_output = str(output.get("name") or output.get("key"))
        return area, raw_device, raw_output, [*names, area]

    def output_name(
        self, agent: Mapping[str, Any], output: Mapping[str, Any], unique_id: str
    ) -> str:
        """The clean name of an output or input entity: the name from the agent
        without a leading area name or device name (TASK-154)."""
        _area, _device, raw, prefixes = self._output_names(agent, output, unique_id)
        return clean_name(raw, prefixes)

    def _clean_output_ids(self, agent: Agent) -> None:
        """Rename each output entity once to its clean entity ID (TASK-154).

        The runtime renames an entity only while its entity ID is the ID
        that HA made from the old names: the area, the device name and the
        output name from the agent. An entity ID that the user changed
        stays. When another entity has the clean ID, the old ID stays too.
        Each rename and each kept old ID goes to the HA log at WARNING. Each
        checked entity gets the registry option ``names_cleaned``, so that
        the check runs once.

        The runtime calls it after the entities wrote the new snapshot: a
        registry change writes the state of a live entity at once, and that
        write must not take the place of the write with the app context.
        """
        agent_id = str(agent["id"])
        entities = er.async_get(self.hass)
        for output_key, output in self.index(agent).outputs.items():
            unique_id = output_unique_id(agent_id, output_key)
            entry = self.own_entity(str(output.get("platform")), unique_id)
            if entry is None:
                continue
            options = dict(entry.options.get(DOMAIN) or {})
            if options.get(NAMES_CLEANED):
                continue
            area, raw_device, raw_output, prefixes = self._output_names(
                agent, output, unique_id
            )
            key = output_device(self.index(agent).devices, output)
            found = self._device_entry(agent_id, key)
            device = (found.name_by_user if found is not None else None) or (
                raw_device if key is None else self.managed_device_name(agent, key)
            )
            old_name = " ".join(p for p in (area, raw_device, raw_output) if p)
            old = f"{entry.domain}.{slugify(old_name)}"
            new_id = entry.entity_id
            if entry.entity_id == old:
                clean = clean_name(raw_output, prefixes)
                parts = " ".join(p for p in (area, device, clean) if p)
                preferred = f"{entry.domain}.{slugify(parts)}"
                available = entities.async_get_available_entity_id(
                    entry.domain, parts, current_entity_id=entry.entity_id
                )
                if available != preferred:
                    # Another entity has the clean ID: a "_2" ID is worse
                    # than the old one, so the old ID stays.
                    _LOGGER.warning(
                        "hagent: kept %s; the clean ID %s is not available",
                        old,
                        preferred,
                    )
                elif available != entry.entity_id:
                    entities.async_update_entity(
                        entry.entity_id, new_entity_id=available
                    )
                    new_id = available
                    _LOGGER.warning(
                        "hagent: renamed %s to %s (clean names); update the "
                        "automations and dashboards that use the old ID",
                        old,
                        new_id,
                    )
            options[NAMES_CLEANED] = True
            entities.async_update_entity_options(new_id, DOMAIN, options)

    def _move_entities(self, agent: Agent, targets: Mapping[str | None, str]) -> None:
        """Put the entity of each output and each input on its device. HA
        removes the entities of a removed device, so the move comes first."""
        agent_id = str(agent["id"])
        entities = er.async_get(self.hass)
        index = self.index(agent)
        devices = index.devices
        items = [
            (item, unique_id(agent_id, key))
            for found, unique_id in (
                (index.outputs, output_unique_id),
                (index.inputs, input_unique_id),
            )
            for key, item in found.items()
        ]
        for item, unique_id in items:
            entry = self.own_entity(str(item.get("platform")), unique_id)
            if entry is None:
                continue  # The platform adds it on its device.
            target = targets[output_device(devices, item)]
            if entry.device_id != target:
                entities.async_update_entity(entry.entity_id, device_id=target)

    def _remove_conversation(self, agent_id: str) -> None:
        self.tracked("conversation").discard(agent_id)
        self._remove_entity("conversation", f"{agent_id}_conversation")

    def _remove_output_entity(self, platform: str, unique_id: str) -> None:
        self.tracked(f"output_{platform}").discard(unique_id)
        self._remove_entity(platform, unique_id)

    def _remove_gone_outputs(self, old: Agent, new: Agent) -> None:
        """Remove the entity of each output that the new snapshot dropped."""
        before, after = output_ids(old), output_ids(new)
        if before is None or after is None:
            return
        for platform, unique_id in before - after:
            self._remove_output_entity(platform, unique_id)

    def _remove_stale_outputs(self) -> None:
        """Remove output entities that the full agent list does not name."""
        wanted: set[tuple[str, str]] = set()
        for agent in self.agents.values():
            ids = output_ids(agent)
            if ids is None:
                return  # An app of revision 1: keep every output entity.
            wanted |= ids
        entities = er.async_get(self.hass)
        for entry in er.async_entries_for_config_entry(entities, self.entry.entry_id):
            if not item_part(entry.unique_id or "").startswith(OUTPUT_PART):
                continue
            if entry.domain not in OUTPUT_PLATFORMS:
                continue
            if (entry.domain, entry.unique_id) not in wanted:
                self._remove_output_entity(entry.domain, entry.unique_id)

    def _remove_input_entity(self, platform: str, unique_id: str) -> None:
        self.tracked(f"input_{platform}").discard(unique_id)
        self._remove_entity(platform, unique_id)

    def _remove_gone_inputs(self, old: Agent, new: Agent) -> None:
        """Remove the entity of each input that the new snapshot dropped."""
        before, after = input_ids(old), input_ids(new)
        if before is None or after is None:
            return
        for platform, unique_id in before - after:
            self._remove_input_entity(platform, unique_id)

    def _remove_stale_inputs(self) -> None:
        """Remove input entities that the full agent list does not name.

        Only the entities with an input unique ID count, so the enabled
        switch of an agent (``<agent ID>_enabled``) never goes. An agent
        without the field ``inputs`` keeps the input entities of its own
        device."""
        wanted: set[tuple[str, str]] = set()
        kept: list[str] = []
        for agent_id, agent in self.agents.items():
            ids = input_ids(agent)
            if ids is None:
                kept.append(input_unique_id(agent_id, ""))
            else:
                wanted |= ids
        entities = er.async_get(self.hass)
        for entry in er.async_entries_for_config_entry(entities, self.entry.entry_id):
            unique_id = entry.unique_id or ""
            if not item_part(unique_id).startswith(INPUT_PART):
                continue
            if entry.domain not in INPUT_PLATFORMS:
                continue
            if unique_id.startswith(tuple(kept)):
                continue
            if (entry.domain, unique_id) not in wanted:
                self._remove_input_entity(entry.domain, unique_id)

    def _remove_stale_devices(self) -> None:
        """Remove agent devices that HA kept from an earlier run, with
        their managed devices. ``_sync_devices`` removes a managed device
        that a listed agent dropped."""
        devices = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(devices, self.entry.entry_id):
            agent_ids = [
                ident for domain, ident in device.identifiers if domain == DOMAIN
            ]
            if not agent_ids or (DOMAIN, agent_ids[0]) == self.hub_identifier:
                continue
            if agent_of(agent_ids[0]) not in self.agents:
                devices.async_remove_device(device.id)

    # ---------------------------------------------------------- commands

    def _client(self) -> LinkClient:
        if self.client is None:
            from .link import LinkUnavailableError  # noqa: PLC0415

            msg = "the hagent integration is not running"

            raise LinkUnavailableError(msg)
        return self.client

    async def invoke(self, fields: Mapping[str, Any]) -> Any:
        """Send an ``invoke`` command and return its response data."""
        timeout = float(fields.get("timeout", 30)) + TRANSPORT_GRACE
        if fields.get("wait") is False:
            timeout = COMMAND_TIMEOUT
        return await self._client().call("invoke", fields, timeout)

    async def set_enabled(self, agent_id: str, enabled: bool) -> None:
        """Turn an agent on or off in the app."""
        await self._client().call(
            "set_enabled", {"agent_id": agent_id, "enabled": enabled}, COMMAND_TIMEOUT
        )

    async def output_image(self, agent_id: str, key: str, sha256: str) -> Any:
        """Ask the app for the bytes of an image output (revision 21)."""
        return await self._client().call(
            "output_image",
            {"agent_id": agent_id, "key": key, "sha256": sha256},
            IMAGE_TIMEOUT,
        )

    async def set_input(
        self,
        agent_id: str,
        key: str,
        value: Any,
        context: Context | None,
        fields: Mapping[str, Any] | None = None,
    ) -> Any:
        """Send the change of a managed input: the command ``input``.

        ``context`` is the HA context of the change. Its user ID is the user
        who acted, or ``None`` for an automation. An app before revision 20
        ignores the name of the user. ``fields`` are more fields of the command.
        """
        user_id = None if context is None else context.user_id
        user = None if user_id is None else await self.hass.auth.async_get_user(user_id)
        return await self._client().call(
            "input",
            {
                "agent_id": agent_id,
                "key": key,
                "value": value,
                "user_id": user_id,
                "user_name": None if user is None else user.name,
                "context_id": None if context is None else context.id,
                **(fields or {}),
            },
            COMMAND_TIMEOUT,
        )

    def agent_for_device(self, device_id: str) -> str | None:
        """The agent ID of an HA device, or ``None``."""
        device = dr.async_get(self.hass).async_get(device_id)
        if device is None or device.config_entry_id != self.entry.entry_id:
            return None
        for domain, ident in device.identifiers:
            if domain == DOMAIN and (domain, ident) != self.hub_identifier:
                # A managed device (TASK-137) belongs to its agent.
                return agent_of(ident)
        return None
