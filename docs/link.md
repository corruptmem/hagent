# hagent integration link

This document is the contract between the hagent app and the hagent
integration. It describes the link protocol, version 1, revision 28.
Design sections 6, 9.2, 9.3, 11 and 15 set the behaviour that the link
carries.

## Terms

- **Integration**: the HA custom integration in
  `components/integration/custom_components/hagent`. HA Core loads it.
- **App**: the hagent app. It runs in its own container.
- **Link**: one WebSocket connection from the integration to the app.
- **Shared secret**: a random text that the app creates on the first start.
  The integration sends it on each connect.
- **Command**: a message from the integration that asks the app to do
  something. Each command has an integer `id`.
- **Response**: the answer of the app to one command. It has the same `id`.
- **Agent snapshot**: the data of one agent that the integration shows on
  the agent device.
- **Delivered result**: a result that the app sent back as response data to
  a waiting `invoke` command.
- **Revision**: the number of a change to protocol version 1 that an older
  integration can ignore. Revision 2 adds managed outputs.
- **Managed output**: an HA entity that an agent defines with its `self`
  tools (design section 11, ADR 2026-11-26). The integration creates it
  under the agent device. Only the owning agent sets its value.
- **Code agent**: an agent of the code harness, which TASK-255.4 removed.
  An app before that release has code agents. The integration still reads
  their fields.
- **Managed input**: an HA entity that an agent defines and that a person
  or an automation changes. See "Managed inputs".
- **Radio tap**: the part of the integration that reads the advert table
  of each HA Bluetooth scanner and sends new records to the app (revision
  18). See "Radio tap".

## Connection

The integration opens a WebSocket to `ws://<host>:<port>/api/link/ws`. The
default port is 8099.

- The upgrade request must carry `Authorization: Bearer <secret>`.
- Since revision 21, the upgrade request carries the header
  `X-Hagent-Integration-Revision` with the revision of the integration, for
  example `24`. A missing or bad header means an older integration (see
  "Kinds of revision 21" and "The light of revision 22").
- If the secret is wrong or missing, the app answers HTTP 401 with the
  error code `unauthorized`. The app does not open the WebSocket.
- The app compares the secret in constant time.
- The Ingress guard does not check the link path, because HA Core connects
  from its own address (design section 6.1). The exemption is for the exact
  path only. The guard checks every other path but `/api/health`, also `/api/link`,
  `/api/link/ws2` and each subpath such as `/api/link/ws/x`.
- The guard compares the raw path, before percent-decoding, because the
  router also matches the raw path. A path with an encoded character, for
  example `/api%2Flink%2Fws` or `/%61pi/link/ws`, is not exempt. A path
  with an encoded separator (`%2F` or `%5C`) is never exempt.
- Each frame holds one JSON object. The largest frame is 16 MiB.
- Both sides send WebSocket pings every 30 seconds.
- The app must answer the upgrade request in 10 seconds and send the `hello`
  in 10 more seconds. Else the integration closes the connection and tries
  again (TASK-273).

The app keeps the secret in the file `link_secret` in its data directory.
Only the owner can read the file (mode 0600). The user reads the host, the
port and the secret from `GET api/integration` in the management API (see
`docs/api.md`) and enters them in the config flow of the integration.
`POST api/integration/secret` makes a new secret and closes each open link
connection. The app then takes no more command from these connections.
TASK-255.6 removed the Supervisor discovery from the app and from the
integration.

## Start of a connection

After the upgrade, the app sends one `hello` message:

```json
{"type": "hello", "protocol": 1, "revision": 21, "installation_id": "<ID>",
 "agents": [<agent snapshot>, ...], "approval_delivery": ["<problem>", ...],
 "credit": {"low": false, "balance_usd": 42.5, "threshold_usd": 5.0},
 "database": {"large": false, "used_mb": 1800.0, "file_mb": 2400.0,
              "threshold_mb": 4096},
 "installation_budgets": [<budget item>, ...],
 "radio": {"bluetooth": {"enabled": false, "interval_seconds": 5.0,
                         "max_records": 1000, "budget_ms": 20.0}}}
```

- `protocol` is the protocol version. The integration closes the link if
  the version is not 1.
- `revision` is the revision of version 1. An app before revision 2 sends
  no `revision`. The integration reads the revision from the fields that
  it finds, not from this number.
- `installation_id` is the ID of the app installation. The config flow uses
  it as the unique ID of the config entry.
- `agents` holds every live agent.
- `approval_delivery` (revision 7) lists the approval delivery problems
  (see "Approval delivery"). Since TASK-159 the app always sends an empty
  list.
- `credit` (revision 12) is the state of the OpenRouter credit balance
  (see "Credit balance").
- `database` (revision 13) is the size of the app database (see "Database
  size").
- `spend` (revision 25) compares the spend that OpenRouter reports with the
  recorded spend (see "Spend comparison").
- `installation_budgets` (revision 14) lists the spent budgets of the
  harnesses (see "Installation budgets").
  The app leaves the field out when it cannot read the budgets.
- `radio` (revision 18) holds the settings of the radio tap (see "Radio
  tap"). The app sends it in each `hello`. The integration keeps the tap
  off, also at a `radio` message, when the `hello` has a revision before
  18.

The `hello` list is complete. The integration removes the device of each
agent that is not in the list. This step also removes an agent that the
user deleted while the link was down.

## Agent snapshot

| Field | Content |
|---|---|
| `id` | The agent ID. |
| `name` | The agent name. |
| `enabled` | True if the agent is on. |
| `version` | The current definition version. |
| `assist` | True if the definition allows Assist. Only then does the integration add a conversation entity. |
| `has_outputs` | True if the definition lists control entities (`tools.ha.control.entities`, the old outputs). |
| `result_type` | `none`, `text` or `structured`. |
| `status` | `idle`, `running`, `budget_spent`, `off` or `error`. A machine agent also has `stopped` and `unavailable` (revision 16, see "Status of a machine agent"). |
| `running` | The number of invocations of the agent that run now. An invocation for an inbox other than `default` does not count: a service of the machine has it, and `status` does not show it either (TASK-266.3). |
| `cost_today_usd` | The spend of the agent today, or `null` if the app does not know it. |
| `cost_day_start` | Revision 24. The start of the budget day of `cost_today_usd` (ISO 8601 with offset). It is the same during the whole budget day. The app leaves the field out when it does not know the spend. The integration gives it to HA as `last_reset` of the sensor "Cost today" (see "Behaviour of the integration"). |
| `last_result` | The last finished invocation, or `null`. |
| `outputs` | Revision 2. The complete list of the managed outputs of the agent, with their values (see "Managed outputs"). An app before revision 2 sends no `outputs`. |
| `outputs_withheld` | Revision 2. `true` when the app left out `outputs` for their size (see "Size limits"). Else the field is not there. |
| `devices` | Revision 6. The complete list of the managed devices of the agent (see "Managed devices"). The app sends it in each snapshot that has `outputs`, and leaves it out when it leaves out `outputs`. |
| `inputs` | Revision 4. The complete list of the managed inputs of the agent, with their values (see "Managed inputs"). The app leaves the field out when it cannot read the inputs, or when they are too large for the `hello`. |
| `budgets` | Revision 5. The spent daily budgets that stop the model calls of the agent (TASK-131): the budget of the agent itself and the budget of the installation. An empty list when every budget is free. The app leaves the field out when it cannot read the budgets. See "Spent budgets". |
| `last_invocation` | Revision 10. The duration of the last finished invocation of the agent, or `null` before the first one (see "Run durations"). The app leaves the field out when it cannot read it. |
| `last_turn` | Revision 10. Code agents only: the duration of the last conversation turn. The app does not send it since TASK-255.4. |
| `pins` | Revision 11. The open pins of the agent: `{"open": <count>, "titles": [...]}`, the titles oldest first (see "Open pins"). The app leaves the field out when it cannot read it. |
| `repo_size` | Revision 14. Code agents only: the git size warning of the agent repository. The app does not send it since TASK-255.4. |
| `blocked` | Revision 3. Code agents only: the failure classes that the agent did not fix. The app does not send it since TASK-255.4. |

The app sets `status` in this order:

1. `off`: the agent is turned off.
2. `running`: one or more invocations run.
3. `budget_spent`: the daily budget of the agent has no money left, or
   `budgets` is not empty.
4. `error`: the last invocation ended with status `error`.
5. `idle`: none of the above.

**Status of a machine agent (revision 16, TASK-210.9).** The state of the
machine comes first. The app sets `status` in this order:

1. `off`: the agent is turned off.
2. `unavailable`: the machine harness does not run. The integration then shows
   the status sensor as unavailable.
3. `stopped`: the operator stopped the machine.
4. `error`: the machine crashed, or it did not start.
5. `stopped`: the machine stopped for another reason. The next work of the
   agent starts it.
6. `budget_spent`: as above.
7. `running`: the agent works on an inbox item.
8. `idle`: none of the above.

An app before revision 16 sends the five first values for a machine agent. An
integration before revision 16 shows the two new values as unknown.

`last_result` has these fields: `invocation_id`, `status`, `path`,
`result`, `finished_at`, and `error` (`code`, `message`) for a failed
invocation. If the JSON text of `result` has more than 16000 characters,
`result` is `null` and `result_clipped` is true.

## Run durations

Revision 10 (TASK-153). A **run** is one finished invocation of an agent:
an inbox item that the agent finished. The **duration** of a run is the time
from `started_at` to `finished_at` of its row in `invocations`, in seconds.
The **window** is the last 100 finished runs.

These invocations are not runs: dry runs, merged (coalesced) invocations,
invocations that never started, and the old conversation turns of code
agents.

The app reads the durations from the newest 2000 invocations of the agent
only. So the cost of a read does not grow with the age of the agent.

| Field | Content |
|---|---|
| `invocation_id` | The ID of the last run. |
| `kind` | The invocation kind: the source of the run (for example `schedule`, `event`, `invoke`, `chat`). |
| `status` | `ok`, `fallback`, `error` or `cancelled`. |
| `duration_s` | The duration of the last run. |
| `ended_at` | The end time of the last run (ISO 8601). |
| `count` | The number of runs in the window. |
| `mean_s` | The mean duration in the window. |
| `p95_s` | The 95th percentile (nearest rank) of the durations in the window. |

The integration shows the object as the sensor "Last run duration" of the
agent device. For an app before TASK-255.4, it also shows `last_turn` as
the sensor "Last turn duration", only for an agent whose snapshot has
`blocked`. Each sensor has the device
class `duration`, the state class `measurement` and the unit `s`, so HA
keeps long-term statistics. The state is the `duration_s` value. The
other fields are attributes. The state is unknown when the field is
`null` or not in the snapshot. An integration before revision 10 ignores
the fields.

## Open pins

Revision 11 (TASK-158). An agent **pins** a chat message when it
needs a response from the operator (`docs/api.md`, "Pins"). A pin is
**open** until the operator or the agent unpins it. An agent has at most
20 open pins.

The snapshot field `pins` holds `open`, the count of open pins, and
`titles`, the titles of the open pins, oldest first. A title has at most
120 characters on one line. The titles are text of the agent model.

The app sends the snapshot of the agent again after each change of its
pins: a pin, an unpin, and a reply of the operator.

The integration shows the field as the sensor "Open pins" of the agent
device. It adds the sensor only for a code agent (a snapshot with
`blocked`), as the turn sensor. So a machine agent has no such sensor yet,
although its snapshot has the field. The state is `open`, with the state class
`measurement`. The attribute `titles` holds at most 20 titles, each cut
to 255 characters. The state is unknown when the field is not in the
snapshot. An app before revision 11 sends no field, so the sensor shows
unknown. An integration before revision 11 ignores the field.

## Spent budgets

A **daily budget** is the most money in USD that the model calls of one
agent, or of all agents of one harness, can cost in one budget day. A
budget day starts at local midnight. A budget is **spent** while its rest
is 0 or less. A budget is also spent after it refused a model call that
did not fit, while its rest stays smaller than that call. A new budget
day, a higher budget or the end of other calls makes it free again.

Each item of `budgets` has these fields:

| Field | Content |
|---|---|
| `scope` | `agent` (the budget of the agent) or `installation` (the budget of the harness of the agent). |
| `harness` | The kind of the harness of an `installation` budget (TASK-208.4). The app leaves it out for an `agent` budget. The integration does not read it. |
| `agent_id` | The agent of an `agent` budget. It can be a parent agent that pays for the calls. The integration raises the agent issue only for the item with the ID of the agent itself. An `installation` budget has no `agent_id`. |
| `budget_usd` | The daily budget in USD. |
| `spent_usd` | The spend of the budget day in USD. |
| `resets_at` | The start of the next budget day (ISO 8601 with offset). |

The app sends the snapshot again when a change of an agent or of the
settings can change a budget, and at the full status refresh.

## Installation budgets

Revision 14 (TASK-208.6). The snapshots name the budget of the harness of
each agent only. So the `hello` field and the message
`installation_budgets` list each spent budget that is not the budget of one
agent:

| Field | Content |
|---|---|
| `scope` | `installation` (the budget of one harness). |
| `harness` | The kind of the harness. |
| `budget_usd` | The daily budget in USD. |
| `spent_usd` | The spend of the budget day in USD. |
| `resets_at` | The start of the next budget day (ISO 8601 with offset). |

The list holds the budget of each harness that has an agent, and of the
default harness. An empty list means that each of these budgets is free.
The app reads the list again after each invocation, after each change of
the settings and at each full status refresh (`link.refresh_seconds`,
default 300 seconds). It sends the message only when the list changed
since its last send. After a `hello` without the field, the app
sends the next list that it reads. A call of no agent (for example the
index of a document that a person uploads) pays from the budget of a
harness. It sends no event, so the app finds that spent budget at the next
refresh.

An app of revision 14 also sends an item with the scope `no_agent`. An
integration of revision 15 or later ignores it.

The snapshots still hold the `installation` items in `budgets`, for an
integration before revision 14.

## Repository size

Revision 14 (TASK-66.21) added the snapshot field `repo_size` for code
agents: `{"git_mb": <size>, "warning_mb": <limit>}` while the git directory
of the agent repository was above a limit, else `null`. The app does not
send the field since TASK-255.4. The integration still reads it from an
older app.

## Managed outputs

Each item of `outputs` has these fields:

| Field | Content |
|---|---|
| `key` | The key of the output inside its agent. |
| `name` | The entity name. HA shows it after the device name. |
| `platform` | `sensor` or `binary_sensor`. Revision 21 adds more (see "Kinds of revision 21"). |
| `unit` | The unit of a numeric sensor, or `null`. |
| `device_class` | An HA device class, or `null`. An enum sensor has `enum`. |
| `state_class` | `measurement`, `total`, `total_increasing` or `null`. |
| `options` | The options of an enum sensor, or `null`. |
| `icon` | An `mdi:` icon, or `null`. |
| `device` | Revision 6. The key of the managed device of the output, or `null` for the agent device. |
| `value` | The value: a boolean, a number, a text or `null`. |
| `attributes` | Revision 9. The attributes of the value: an object. Before revision 17, each value is a text, a number, a boolean or `null`. Since revision 17, each value is a JSON value, lists and objects too. An empty object means no attributes. See "Output attributes". |
| `value_at` | The time of the last change of the value, or `null` before the first write. |
| `context_id` | The HA context ID of the last change, or `null`. |

The app sends an `agent` message for the agent after each change of an
output: a create, a spec change, a delete or a new value. A write of an
unchanged value (a confirmation) sends no message.

The integration does this:

- It adds one entity for each output, on the platform that `platform`
  names. The unique ID is `<agent ID>_output_<key>`, so the entity ID
  stays the same across restarts. The entity belongs to the agent device,
  or to its managed device (revision 6, see "Managed devices").
- It removes the entity of each output that leaves the list of its agent.
  The `hello` list is complete: after a connect, the integration also
  removes each output entity that no agent lists.
- A snapshot without `outputs` adds and removes no output entity. An app
  before revision 2 never sends the field. An app of revision 2 leaves it
  out when it cannot read the outputs of the agent, or when the outputs
  list is too large (see below). In the second case the snapshot has
  `outputs_withheld: true`. The integration then keeps the last output list
  of the agent. When the app sent that list on the same connection, the
  entities keep their values. A list from before the connection only keeps
  the entities: its values can be old, so the entities are unavailable until
  the app sends `outputs` again.
- When a spec change changes the `unit` of an output, the app sets `value` to
  `null` and clears `attributes`, in the same snapshot as the new unit
  (TASK-279). `value_at` gets the time of the change. So the integration never
  gets an old value with a new unit. A first unit and a removed unit are
  changes too.
- The entity shows the app value when `value_at` is set. Before that, it
  is `unknown`. The integration uses no HA restore: the app holds the
  value.
- The entity is unavailable while the link is down, while its agent or
  its output is gone, and while the snapshot has `outputs_withheld: true`.
  The status sensor of the agent then has the attribute
  `outputs_withheld: true`.
- When `value_at` changes, the entity writes the new state with the HA
  context `context_id`. The app knows this context ID, so that it can
  tell a write of the agent from an external change (design section 12).
- The integration drops a `device_class` or `state_class` that its HA Core
  does not know.

Size limits: the frame limit is 16 MiB in both directions. A larger frame
closes the link. So the app sends an agent snapshot without `outputs` when
the `outputs` list is larger than 1 MiB. When a `hello` is larger than
16 MiB, the app also leaves out `outputs` of the largest agents until it
fits. In both cases the snapshot has `outputs_withheld: true`, and the app
logs one error when an agent goes into this state and one line when it
comes out. A create or an update of an output that can pass the 1 MiB
bound fails (`outputs_too_large`). A value write with attributes that
make the list pass the bound also fails (`outputs_too_large`). A value
write without attributes cannot fail on size. So the bound only protects
against bugs.
- The entity offers no service. No HA user, automation or other agent can
  set its value. Other agents read it as a normal HA entity.

## Managed devices

Revision 6 (TASK-137). A **managed device** is an HA device that an agent
defines to group its outputs. Each item of `devices` has these fields:

| Field | Content |
|---|---|
| `key` | The key of the device inside its agent. |
| `name` | The device name. HA shows it before the name of each output on it. The integration removes a leading area name (TASK-154). |
| `suggested_area` | An HA area ID or area name, or `null`. |
| `model` | The model text of the device, or `null`. |

The integration does this:

- It keeps one HA device for each item. The identifier is
  `<agent ID>_device_<key>`, the manufacturer is `hagent`, the model is
  `model` or `Agent device`, and `via_device` is the agent device. A new
  `name` or `model` changes the device. A name that the user set in HA
  still wins.
- It sets the area only when it creates the device: first the area with
  the ID `suggested_area`, else the area with that name. An unknown area
  is ignored, so the text of an agent never creates an HA area. A later
  change of the area in HA wins.
- Clean names (TASK-154): HA makes the ID of a new entity from the area,
  the device name and the entity name. The device name loses a leading
  name of the HA area of the device. The entity name of an output loses a
  leading area name or device name. The match ignores case and takes
  whole words only, and a name never becomes empty. Only an area that HA
  assigned counts, so that the room stays in the entity ID. Example: the
  device "Utility Room Climate Fusion" in the area Utility Room shows as
  "Climate Fusion", and its output "Utility Room Absolute Humidity" gets
  the ID `sensor.utility_room_climate_fusion_absolute_humidity`.
- It renames each output entity once to its clean ID, and only while the
  entity ID is the ID that HA made from the old names. An entity ID that
  the user changed stays. When another entity has the clean ID, the old
  ID also stays: the integration never makes a `_2` ID. The registry
  option `names_cleaned` (domain `hagent`) marks a checked entity. The
  integration logs each rename and each kept old ID at WARNING, with the
  old and the new ID. HA keeps the history of a renamed entity.
- It puts each output whose `device` names a listed device on that
  device. Another output stays on the agent device. When `device`
  changes, it moves the entity in the entity registry.
- It removes each managed device that leaves the list, after it moved the
  entities of the outputs away: HA removes the entities of a removed
  device. It also removes the managed devices of a removed agent and, after
  a connect, of each agent that the `hello` list does not name.
- A snapshot without `outputs` changes no device: the integration keeps
  the last device list with the last output list. A snapshot with
  `outputs` but without `devices` comes from an app before revision 6:
  the agent then has no managed device, and each output is on the agent
  device.
- An integration before revision 6 ignores both fields: each output stays
  on the agent device.
- The action `hagent.invoke` with a managed device, or an entity on it,
  as its target invokes the agent of the device.

## Output attributes

Revision 9 (TASK-152). An **output attribute** is a name and a value that
an agent writes together with the value of a managed output. The entity
shows the attributes as its state attributes. Since revision 17
(TASK-253), the value of an attribute is a JSON value: a text, a number, a
boolean, `null`, a list or an object.

- The app checks each write (`docs/api.md`, "Output attributes"): names
  `[a-z][a-z0-9_]*`, JSON values, and at most 14336 bytes as JSON. It
  refuses the names that HA sets itself, for example `friendly_name`,
  `unit_of_measurement`, `device_class`, `state_class`, `options` and
  `icon`.
- The integration drops each name that HA sets itself, also from an app
  that does not check them. It also drops each value that HA cannot
  encode, for example an integer outside the 64-bit range.
- An integration before revision 17 drops each list and object value. It
  also shows at most 16 attributes.
- The attributes are part of the value. A write without attributes clears
  them. A write of the same value with other attributes is a change: the
  app sends an `agent` message with a new `value_at` and `context_id`.
- An app before revision 9 sends no `attributes`. The integration then
  shows no extra attributes. An integration before revision 9 ignores the
  field.

## Shadow mode

Revision 8 (TASK-150) changed the content of the snapshot for code agents in
shadow mode. In that mode, the app recorded the writes of the agent and did
not carry them out. TASK-255.4 removed the mode with the code harness. The
revision added no field and no message, so the integration needs no change.

## Managed inputs

Revision 4 (TASK-83, TASK-271). A machine agent defines its inputs with the
`/inputs` routes of its channel (`design-machine.md` section 5.3.1). A
person, an automation or a dashboard changes the entity in HA. The change
becomes an item in an inbox of the agent.

An app from TASK-255.4 to revision 19 has no inputs and sends an empty list.
An older app has inputs of code agents, with the same fields.

Each item of `inputs` has these fields:

| Field | Content |
|---|---|
| `key` | The key of the input inside its agent. |
| `name` | The entity name. HA shows it after the device name. |
| `platform` | `button`, `select`, `number`, `text` or `switch`. Revision 21 adds more (see "Kinds of revision 21"), and revision 22 adds `light`. |
| `icon` | An `mdi:` icon, or `null`. |
| `device_class` | `identify`, `restart` or `update` for a button, `outlet` or `switch` for a switch, else `null`. |
| `options` | The options of a select, else `null`. |
| `min`, `max` | The range of a number, or the length range of a text, else `null`. |
| `step` | The step of a number, else `null`. |
| `unit` | The unit of a number, or `null`. |
| `mode` | The HA display mode of a number (`auto`, `box` or `slider`), else `null`. |
| `device` | Revision 20. The `key` of the managed device of the input (see "Managed devices"), or `null` for the agent device. |
| `value` | The current value: an option, a number, a text, a boolean, or `null`. A button always has `null`. Before the first change, the value is `initial` of the declaration, or `null`. |
| `value_at` | The time of the last change, or `null` before the first change. For a button, the time of the last press. |
| `user_id` | The HA user of the last change, or `null`. |
| `context_id` | The HA context ID of the last change, or `null`. |

The app sends an `agent` message for the agent after each change: a new,
changed or removed input, and each new value. `user_id` is `null` for a
value that the agent sets itself.

When the agent changes the `unit` of a number, the app drops the old value in
the same snapshot (TASK-279). The value becomes `initial` of the new
declaration, or `null`. `value_at`, `user_id` and `context_id` become `null`.
A first unit and a removed unit are changes too.

The integration does this:

- It adds one entity for each input, on the platform that `platform`
  names. The unique ID is `<agent ID>_input_<key>`, so the entity ID
  stays the same across restarts of HA and of the app, and across reloads
  of the agent.
- It puts the entity on the managed device that `device` names. The entity
  is on the agent device when `device` is `null`, when the list `devices`
  lacks the device, and when the app is older than revision 20. A move keeps
  the entity ID. The integration moves the entities before it removes a
  device, because HA removes the entities of a removed device.
- It removes a leading area name or device name from the entity name, as for
  an output.
- It removes the entity of each input that leaves the list of its agent.
  After a connect, it also removes each input entity that no agent lists.
  The enabled switch of an agent is not an input, so it stays.
- A snapshot without `inputs` adds and removes no input entity. The
  integration keeps the last input list of the agent. As for the outputs, a
  list from before the connection only keeps the entities: they are
  unavailable until the app sends `inputs` again.
- The entity shows the value of the app. When `value_at` changes, the
  entity writes the new state with the HA context `context_id` and the
  user `user_id`. The logbook thus names the user who acted.
- The entity is unavailable while the link is down and while its agent or
  its input is gone.
- A press, a selection, a new number or text, and a toggle send the
  command `input`. A refused command raises an HA error, and the entity
  keeps the value of the app. A button is the exception: HA Core writes
  the time of the press as the button state before the entity sends the
  command. A refused press thus still changes the button state.

An older integration ignores `device`. It shows each input on the agent
device.

The app bounds the inputs with the limits of the outputs: the count
of the outputs and the inputs together, the key patterns and the
platforms (`guardrails.max_outputs`, `guardrails.output_keys`,
`guardrails.output_platforms`). The link form of the inputs of one agent
has at most 1 MiB. The app refuses an input past one of these limits. When a `hello` is still larger than 16 MiB after the app left out
the outputs, the app also leaves out `inputs` of the largest agents.

## Kinds of revision 21

Revision 21 (TASK-272) adds kinds of outputs and inputs, and more options of
each kind.

- **An older integration**: the app leaves out of its snapshots each output and
  input that it cannot handle: the new platforms, and a sensor with the
  `device_class` `date` or `timestamp`, a sensor with the `device_class` `uptime` that
  has a value, or a sensor with the `state_class`
  `measurement_angle`. The other entities of the agent stay. The `PUT` of the
  agent then answers with the field `warning` with the code
  `integration_too_old`.
- **An older app** sends none of the new fields and kinds.
- **New fields**: a new field of an item is in the snapshot only when the agent
  set it. The tables above list the fields that each item has, with `null` for
  no value.

### Date, time and datetime inputs

| `platform` | `value` |
|---|---|
| `date` | `YYYY-MM-DD`. |
| `time` | `HH:MM:SS`. |
| `datetime` | ISO 8601 with an offset. The app takes each offset and `Z`. It stores and sends UTC with whole seconds, for example `2026-01-31T07:30:00+00:00`. |

The command `input` takes the same forms.

### Climate and fan inputs

The value of a `climate` and of a `fan` is an object. It has each field that the
spec permits, with `null` for a field that nobody set yet.

**The patch**: the command `input` holds a patch in `value`: an object with only
the settable fields that change. The app applies it to the current value, so two
changes of different fields both stay. The app refuses an unknown field and a
reported field with `invalid_value`. A patch that changes nothing gives
`{"status": "unchanged"}`.

The spec of a `climate`:

| Field | Value |
|---|---|
| `hvac_modes` | 1 to 7 of `off`, `heat`, `cool`, `heat_cool`, `auto`, `dry`, `fan_only`. |
| `unit` | `°C` or `°F`: the unit of each temperature. |
| `target` | `single`, `range`, `both` or `none`: the target temperatures. |
| `min_temp`, `max_temp` | Numbers. Always in the snapshot. |
| `target_temp_step`, `precision` | Numbers. `precision` is 0.1, 0.5 or 1. Optional. |
| `target_humidity` | `true`: a person can set a target humidity. Optional. |
| `min_humidity`, `max_humidity` | Whole numbers from 0 to 100. Always in the snapshot. |
| `target_humidity_step` | A whole number. Optional. |
| `preset_modes`, `fan_modes`, `swing_modes`, `swing_horizontal_modes` | Lists of 1 to 50 texts. Optional. |

The value of a `climate`:

| Field | In the value when | Settable |
|---|---|---|
| `hvac_mode` | always | yes |
| `target_temperature` | `target` is `single` or `both` | yes |
| `target_temperature_low`, `target_temperature_high` | `target` is `range` or `both` | yes |
| `target_humidity` | the spec has `target_humidity` | yes |
| `preset_mode`, `fan_mode`, `swing_mode`, `swing_horizontal_mode` | the spec has the list | yes |
| `current_temperature`, `current_humidity`, `hvac_action` | always | no: only the agent reports them |

- `null` in a patch clears a target.
- The app checks a temperature against `min_temp` and `max_temp`, not against the
  step.
- `{"on": true}` sets the last mode that was not `off`, or the first such mode of
  the spec. `{"on": false}` sets `off`. `on` stands alone in its patch and is not a
  field of the value.

The spec of a `fan` has the optional fields `speed_count` (1 to 100),
`preset_modes`, `oscillate` and `direction` (`true`: the fan can do it). The value of
a `fan`:

| Field | In the value when | Value |
|---|---|---|
| `on` | always | A boolean. |
| `percentage` | the spec has `speed_count` | A whole number from 0 to 100. |
| `preset_mode` | the spec has `preset_modes` | One of them. |
| `oscillating` | the spec has `oscillate` | A boolean. |
| `direction` | the spec has `direction` | `forward` or `reverse`. |

- The percentage 0 means off. A percentage above 0 or a preset means on.
- A preset sets the percentage to `null`, and a percentage sets the preset to
  `null`.
- `{"on": true}` goes back to the last percentage or preset. When there is none, the
  speed is `null`.
- The app refuses a patch with a contradiction, for example
  `{"on": false, "percentage": 50}`.

When the agent changes the `unit` of a climate, the app sets each temperature of
the value to `null`.

### To-do list inputs

The spec of a `todo` has the field `features`: the things that a person can do. It
is always in the snapshot. The names are `create`, `update`, `delete`, `move`,
`due_date`, `due_datetime` and `description`.

The value is the full list. It has at most 200 items and 64 KiB as JSON. Each item
has these fields:

| Field | Value |
|---|---|
| `uid` | The ID of the item. The app makes it. |
| `summary` | A text of 1 to 255 characters. |
| `status` | `needs_action` or `completed`. |
| `due` | `null`, `YYYY-MM-DD`, or UTC time with whole seconds. |
| `description` | `null` or a text of at most 1000 characters. |
| `completed` | `null`, or the UTC time when the item became `completed`. |

The command `input` holds one **operation** in `value`:

| Operation | Meaning |
|---|---|
| `{"op": "create", "item": {"summary", "due", "description"}}` | Adds an item at the end. `status` is also permitted. |
| `{"op": "update", "uid", "changes": {}}` | Changes the named fields of one item. `null` clears `due` and `description`. |
| `{"op": "delete", "uids": []}` | Deletes one or more items. |
| `{"op": "move", "uid", "previous_uid"}` | Moves an item after another one. `previous_uid` `null`: to the start. |

- The app refuses the full operation with `invalid_value` when one `uid` is not in
  the list, or when `features` does not permit the operation.
- Each operation is one inbox item of the agent. It holds the operation and its
  items, never the full list. Operations never merge.
- HA gives a move no user, so its `user_id` and `context_id` are `null`.

### Read-only fan and to-do outputs

An output can have the platform `fan` or `todo`. HA shows it and offers no control:
the integration sets no feature flags.

- `fan`: the spec has the same fields as the `fan` input. The value is the same
  object, or `null`.
- `todo`: the value is the full list of items, as for the input, or `null`. The agent
  can give a `uid` of at most 64 characters. An item with no `uid` gets one from its
  summary.

### Event outputs

The spec of an `event` has `event_types` (1 to 50 texts) and the optional
`device_class`: `button`, `doorbell` or `motion`. A `doorbell` needs the type `ring`.

In a snapshot, `value` is the type of the last event, `attributes` are its
attributes and `value_at` is its time. **A snapshot never fires an event.** The
snapshots coalesce, so each event has its own message.

App to integration:

```json
{
  "type": "output_event",
  "id": "01KBZ6V6Q0T0N8K8M9G5J5W3XD",
  "agent_id": "…",
  "key": "bell",
  "event_type": "ring",
  "attributes": {"door": "front"},
  "context_id": "01KBZ6V6PZ3D1X3Y3V7N8K2M4F",
  "at": "2026-01-31T07:30:00.000000+00:00"
}
```

Integration to app, one time for each event:

```json
{"type": "output_event_result", "id": "01KBZ6V6Q0T0N8K8M9G5J5W3XD", "ok": true}
```

```json
{
  "type": "output_event_result",
  "id": "01KBZ6V6Q0T0N8K8M9G5J5W3XD",
  "ok": false,
  "error": {"code": "entity_disabled", "message": "…"}
}
```

| Code | Meaning |
|---|---|
| `unknown_output` | The integration has no such output. |
| `entity_disabled` | A person disabled the entity in HA. |
| `not_ready` | HA has not added the entity in time. |
| `invalid_event` | The event type is not one of the entity. |

- The answer is not a command: the app sends no `response` to it.
- The app sends a snapshot of the agent on the same connection just before the
  event, so the integration knows the entity.
- That snapshot makes an unavailable event output available. It stays
  available when HA does not take the event. HA shows two state changes: first the
  old event, then the new one.
- The app sends the events of one agent one after the other, and waits for each
  answer. Two equal events are two events with two IDs.
- The integration fires the event at most 3 s after it got the message, never later.
  It ignores an ID that it handled.
- The app waits at most 5 s. Then the agent gets the error `delivery_unknown`. The app
  never sends an event again, also not after a restart or a new connection.
- The app stores an event only after `ok` `true`.
- With no connected integration of revision 21, the agent gets `ha_unavailable`.
- With more than one connection, only the newest one gets the event.

### Image outputs

An `image` has no more spec fields. The value is `null` or this object:

| Field | Value |
|---|---|
| `sha256` | The hash of the bytes, 64 hex digits. |
| `content_type` | `image/png`, `image/jpeg`, `image/webp` or `image/gif`. The app reads it from the first bytes. |
| `size` | The bytes, at most 4 MiB. |

`value_at` is the time of the image. A snapshot never holds the bytes. The integration
asks for them with a command, for example when HA opens the image:

```json
{"id": 7, "type": "output_image", "agent_id": "…", "key": "plot", "sha256": "…"}
```

The `data` of the response:

```json
{"sha256": "…", "content_type": "image/png", "data": "<base64>"}
```

The app keeps only the newest image. It answers `not_found` for another `sha256`: a new
snapshot is then on its way. The integration checks the hash, the size and the first
bytes, and keeps the bytes of the newest image.

### Device tracker outputs

The spec of a `device_tracker` has `source_type`: `gps`, `router`, `bluetooth` or
`bluetooth_le`. It is always in the snapshot. The value is one of:

- `{"latitude": 1.5, "longitude": 2.5, "accuracy": 10}`: a position. `accuracy` is in
  metres and is always there.
- `{"in_zones": ["zone.home"]}`: at most 20 zones of HA. An empty list means away.
- `null`: not known.

A position is sensitive. No log and no write history of the app holds it, and the
integration must not log it. A person in HA uses a tracker only when the user links
the tracker to the person.

### New options of the existing kinds

Each output and each input can have these fields:

| Field | Value |
|---|---|
| `entity_category` | `diagnostic`. An input can also have `config`. |
| `enabled_default`, `visible_default` | A boolean. HA reads them only when it first registers the entity. |
| `attribution` | A text of 1 to 255 characters. |
| `assumed_state` | A boolean. Only an input has it. |

Some kinds have more fields:

| Item | Field | Value |
|---|---|---|
| output | `available` | `false`: the entity is unavailable. `value` is then `null`, but an `event` and an `image` keep their last value. Without the field, the entity is available. |
| `sensor` | `suggested_display_precision` | A whole number from 0 to 15. |
| `sensor` | `suggested_unit` | A unit into which HA can convert `unit`. |
| `sensor` | `state_class` | Also `measurement_angle`, with the unit `°`. |
| `sensor` | `last_reset` | UTC time, next to `value`. Only with the `state_class` `total`. |
| `number` | `device_class` | An HA number class that permits `unit`. |
| `text` | `mode` | `text` or `password`. |
| `text` | `pattern` | A pattern that must cover the full text. See below. |
| device | `manufacturer`, `model_id`, `sw_version`, `hw_version`, `serial_number` | A text of at most 80 characters. |
| device | `configuration_url` | An `http` or `https` URL of at most 500 characters, with no user name. |

The value of a sensor with these device classes is a time:

- `date`: `YYYY-MM-DD`.
- `timestamp` and `uptime`: UTC with whole seconds, for example
  `2026-01-31T07:30:00+00:00`. For `uptime` it is the time of the start.

**The pattern**: HA Core runs the pattern in its event loop, so the app permits
only a small grammar. An item is a character, `.`, a character class or one of
`\d`, `\w`, `\s` and escaped punctuation. One of `?`, `*`, `+`, `{m}` and `{m,n}`
can follow an item. At most two of them can permit more than one count. The
pattern has no groups, no alternatives and no anchors, and at most 100
characters. The text of a character class must not contain `--`, `&&`, `||` or `~~`, also
not after a backslash. The integration checks the text too, with a match of the full text.

**The password**: the link and the database hold the value as plain text. The app
gives it to the agent only. The management API sends `value: null` and
`value_set`. HA hides only the characters in the text field: the state and the history
in HA hold the text. An error message of HA 2026.10 about a refused text holds it too.

## The light of revision 22

Revision 22 (TASK-275) adds the input `light`.

- **An older integration** (revision 21 or lower): the app leaves each light out of its
  snapshots. The other entities of the agent stay. The `PUT` of the agent answers with
  the `warning` `integration_too_old`, and the message names revision 22.
- **An older app** never sends a light. The integration works with it as before.
- **There is no light output.** HA permits `light.turn_on` for each light, so HA would
  show a control that always fails.

A **color mode** is one way to give a colour, with the names of HA. The spec of a
`light`:

| Field | Value |
|---|---|
| `color_modes` | A list of `onoff`, `brightness`, `color_temp`, `hs`, `xy`, `rgb`, `rgbw`, `rgbww` and `white`. Always in the snapshot. Default: `["onoff"]`. `onoff` and `brightness` stand alone. `white` needs one of `hs`, `xy`, `rgb`, `rgbw` and `rgbww`. |
| `min_color_temp_kelvin`, `max_color_temp_kelvin` | Whole numbers from 1000 to 40000. Only with the color mode `color_temp` or `rgbww`, and then always in the snapshot. Default: 2000 and 6535. |
| `effects` | A list of 1 to 50 texts, at most 4096 bytes. Optional. |
| `transition` | `true`: a person can give a transition time. Optional. |
| `flash` | `true`: a person can make the light flash. Optional. |

The value of a `light` is an object. It has each field that the spec permits, with
`null` for a field that nobody set yet:

| Field | In the value when | Value |
|---|---|---|
| `on` | always | A boolean. |
| `brightness` | `color_modes` is not `["onoff"]` | A whole number from 1 to 255. |
| `color_mode` | the spec has a color mode with a field below | The color mode in use. |
| `color_temp_kelvin` | the spec has `color_temp` | A whole number in the range of the spec. |
| `hs_color` | the spec has `hs` | `[0 to 360, 0 to 100]`, with at most 3 decimals. |
| `xy_color` | the spec has `xy` | `[0 to 1, 0 to 1]`, with at most 6 decimals. |
| `rgb_color`, `rgbw_color`, `rgbww_color` | the spec has the color mode | 3, 4 or 5 whole numbers from 0 to 255. |
| `effect` | the spec has `effects` | One of them. |

The command `input` holds a patch, as for a climate. The rules:

- The brightness 0 means off. The light keeps its last brightness.
- Off changes only `on`. The value keeps the brightness, the colour and the effect. So
  `{"on": true}` alone brings them back.
- A patch with a brightness above 0, a color mode, a colour or an effect, and with no
  `on`, turns the light on. A patch with `"on": false` can set these fields for the next
  time.
- A colour field sets `color_mode` and sets the other colour fields to `null`. The app
  refuses a patch with two colours, or with a `color_mode` that does not agree with
  the colour.
- `white` has no field: its value is the brightness. The patch is
  `{"color_mode": "white", "brightness": 128}`.
- A change of the colour keeps the effect. `{"effect": null}` ends it. An action of HA
  cannot send `null`, so put `off` in `effects` when a person or a scene must be able to
  end an effect. The integration then shows `null` as the effect `off`.
- A new spec with another range moves the colour temperature to the nearest limit.

**The action.** A patch from HA can also hold `transition` (0 to 6553 seconds) and
`flash` (`short` or `long`), when the spec permits them. They tell the agent how to make
this one change. They are no state: they are never in the value and never in a
snapshot. The app refuses them in a write of the agent.

- The inbox item holds them in the field `action`, next to `changes`, for example
  `{"transition": 2.5}`. An item with none of them has no `action`.
- A flash with no other change also makes an item. `changes` is then `{}`, and the value
  and its time stay. A transition with no change makes no item.
- When changes merge in one item, `changes` names the fields of all of them. The newest
  flash stays, also when a later change has none. The transition is the one of the
  newest change of the value. When that change has none, the item has none. So a slow
  sunrise that waits does not slow down a later "off". The transition of a flash with no
  other change counts only when no change of the value waits.

The integration sets a colour temperature that is out of the range to the nearest limit
before it sends the patch, because HA does not check the range. The app refuses a value
out of the range.

## Approval delivery

TASK-159 removed the approvals. The app now sends an empty
`approval_delivery` list in each `hello` and sends no `approval_delivery`
message. The empty list clears the repair issue of an older release. The
integration keeps its handling, so an older app still works with it. The
protocol revision stayed 11. The rest of this section describes revision 7.

An **approval delivery problem** (TASK-138) was a reason why an approval
notification or a notice did not reach an approver. Examples: the approver
has no notify target, a notify service matches two mobile_app devices with
the same name, or HA refused the send. The app keeps the problems of the
last send or check (`docs/api.md`, "List approval requests"). The list
holds at most 20 problems of at most 500 characters each.

The app sends the list in the `hello` and in an `approval_delivery`
message each time it changes. An empty list means that the last send or
check reached each approver.

## Credit balance

Revision 12 (TASK-186). The **credit balance** is the amount that the
OpenRouter account of the app can still spend. The app reads it every 15
minutes, and soon after a model call fails with HTTP 402. It reads it only
when an OpenRouter key is set.

The `credit` object has these fields:

| Field | Meaning |
|---|---|
| `low` | True while the balance is below the threshold (the setting `low_credit_threshold_usd`). False when the balance is at or above the threshold, when the threshold is 0, and without an OpenRouter key. `null` when a key is set but the app has no good read yet, for example in the first minute after an app start. |
| `balance_usd` | The balance in USD, or `null` when it is unknown. |
| `threshold_usd` | The threshold in USD, or `null` without an OpenRouter key. |

The app sends the object in the `hello` and in a `credit` message each
time `low` changes. The first good read after a start always sends a
`credit` message. A failed read keeps the last good balance, so one
failure does not change `low`.

## Spend comparison

Revision 25 (TASK-293.12). The **provider spend** is the amount that
OpenRouter reports for its account in one budget day. The **recorded spend**
is the cost of the OpenRouter calls that the app recorded in the same time.
The app compares them after each read of the credit balance. It uses the
numbers of today and of yesterday. The time starts and ends at a read, so one
read alone gives nothing to compare.

The `spend` object has these fields:

| Field | Meaning |
|---|---|
| `differs` | True while the provider spend of a day is above the recorded spend by more than the setting `spend_difference_usd`. False when no day differs, when the setting is 0, and without an OpenRouter key. `null` when a key is set but the app has nothing to compare, for example before the first good read after its start. |
| `day` | The newest budget day that differs, or `null`. |
| `provider_usd` | The provider spend of this day in USD, or `null`. |
| `recorded_usd` | The recorded spend of this day in USD, or `null`. |
| `threshold_usd` | The setting in USD, or `null` without an OpenRouter key. |

The app sends the object in the `hello` and in a `spend` message each time
`differs` or a number of the issue changes.

## Database size

Revision 13 (TASK-219). The app keeps its data in one SQLite database file.
The **used size** is the size of the file less its free pages. When the app
deletes rows, the pages become free: the used size falls, but the file
keeps its size until a `VACUUM`. SQLite uses the free pages again for new
rows. The app reads the size every 15 minutes, and the first time 30
seconds after its start.

The `database` object has these fields:

| Field | Meaning |
|---|---|
| `large` | True while the used size is above the threshold (the setting `database_warning_mb`). False when the used size is at or below the threshold, and when the threshold is 0. `null` before the first read after an app start. |
| `used_mb` | The used size in MiB, or `null` before the first read. |
| `file_mb` | The size of the database file in MiB, or `null` when it is unknown. |
| `threshold_mb` | The threshold in MiB, or `null` before the first read. |

The app sends the object in the `hello` and in a `database` message each
time `large` changes. The first read after a start always sends a
`database` message.

## Radio tap

Revision 18 (TASK-254.1). The radio tap gives agents raw Bluetooth data.
HA does not give this data through its API. The habluetooth manager
filters what callbacks and `bluetooth/subscribe_advertisements` see. It
drops most Apple-only adverts and repeats with the same payload. It also
drops every scanner except the one that owns a device. The tap reads the
advert table of each scanner instead, so these filters do not apply. The
tap is the one stated exception to the thin integration (design
section 6).

Terms:

- **Scanner**: one HA Bluetooth scanner, a local adapter or a proxy. Its
  `source` is its address.
- **Scanner table**: the last advert of each device that one scanner
  heard, with its time.
- **Pair**: one scanner and one device address.
- **Poll**: one read of the scanner tables on the HA event loop.
- **IRK** (identity resolving key): the key of a Private BLE Device
  config entry. It resolves the random resolvable addresses of one device.

### Settings

The `radio` object of the `hello` and of the `radio` message:

```json
{"bluetooth": {"enabled": true, "interval_seconds": 5.0,
               "max_records": 1000, "budget_ms": 20.0}}
```

| Field | Content | Bounds of the integration |
|---|---|---|
| `enabled` | `true` starts the tap. Any other value stops it. | |
| `interval_seconds` | The time between two polls. | 1 to 300, default 5 |
| `max_records` | The most records of one poll. | 10 to 20 000, default 1000 |
| `budget_ms` | The longest time of one poll on the HA event loop. | 2 to 100, default 20 |

The integration does not trust the app. It puts each value into its
bounds. It uses the default for a value that is not a number. The tap is
off until the app asks for it. The app sends the settings in each `hello`,
from the `radio` section of its options (`bluetooth`, off by default). A
`hello` without the field stops the tap. A link drop also stops it. The
integration option "Allow the radio tap" (`radio_tap`, on by default) can
keep the tap off also when the app asks for it.

The tap does nothing when the HA Bluetooth integration is not set up. The
integration lists `bluetooth` and `private_ble_device` only in
`after_dependencies`: it does not need them.

### The poll

Each poll does these steps:

1. It lists the scanners (`bluetooth.async_current_scanners`).
2. For each scanner, it reads `discovered_device_timestamps`: the advert
   time of each address. It keeps the time that it sent last for each
   pair. Only a pair with a newer time goes out. The table updates the
   time at each advert, also at a repeat with the same payload. So a
   device that advertises often goes out at each poll.
3. For each new advert only, it reads
   `get_discovered_device_advertisement_data`. The raw packet has no
   public read for one address. The tap reads it from the scanner
   attribute `_previous_service_info` (`cdef public` in habluetooth 7). It
   sends `null` when that read fails.
4. It stops at `max_records` or at `budget_ms`, whichever comes first. It
   checks the time before each table read and after each record, so it
   stops within one record of the budget. It encodes each record inside
   the budget, so the send has no large JSON work left.
5. The next poll continues from the same scanner and table position (the
   cursor). It reads that table to its end, then the other scanners. It
   does not wrap inside the cursor scanner: the start of that table waits
   for the next lap. So a busy scanner cannot keep the cursor, and no
   scanner waits behind the others.
6. A poll that reaches the budget logs one warning. The warning gives the
   poll time, and the number and time of the garbage-collector runs inside
   the poll. The tap then skips the next poll.

The default record limit aims below what fits in the budget, so that a
poll normally stops at the limit. In a test with 34 scanners and 750
devices (all pairs changed, asyncio debug mode on), a full read of 25 500
records took about 220 ms (9 µs a record). A poll of 1000 records took a
median of 12 to 17 ms. A pause of the Python garbage collector inside a
poll can still hold the loop for up to about 10 ms more than the budget.
The live figures can differ (TASK-254.1 notes).

The tap is fail-soft:

- A scanner without the expected attributes logs one error. The tap skips
  that scanner and sends nothing for it.
- A record that fails (for example after a change of the habluetooth API)
  logs one error. The tap marks the pair as sent and goes on with the next
  record. The pair goes out again at its next advert, if the read then
  works.
- Any other error of a scanner or of a poll logs one error. The tap goes
  on with the next scanner or the next poll. It sends the records that it
  read before the error. No error reaches HA.

### Messages and flow control

The integration sends the records with the command `radio_records`:

```json
{"type": "radio_records", "id": 7, "source": "bluetooth",
 "scanners": [{"source": "AA:BB:CC:00:00:01", "name": "Hall proxy",
               "device_id": "<HA device ID>", "area_id": "hall",
               "connectable": true, "records": [<record>, ...]}]}
```

Each message holds at most 256 KiB of UTF-8 JSON. This is far below the
1 MiB at which the app parses a frame in pieces (design section 6). A poll
can send several messages. A scanner whose records span two messages
appears in both. One sender task sends the messages one at a time and
waits for each response. While more than 8 messages wait, the tap skips
its polls and logs one warning. The records of a message that fails are
lost. The next advert sends the pair again.

Scanner fields:

| Field | Content |
|---|---|
| `source` | The scanner address. |
| `name` | The scanner name of habluetooth. |
| `device_id` | The HA device of the scanner, or `null`. The integration reads `source_device_id` of the Bluetooth config entry of the scanner. Without it, the integration looks for a device with the Bluetooth or network MAC connection of the address. |
| `area_id` | The HA area of that device, or `null`. |
| `connectable` | `true` for a scanner that can connect to devices. |

Record fields:

| Field | Content |
|---|---|
| `address` | The device address. |
| `rssi` | The signal strength in dBm. |
| `tx_power` | The TX power of the advert, or `null`. |
| `name` | The local name of the advert, or `null`. |
| `manufacturer_data` | An object: the manufacturer ID (decimal text) to the data as hex. Apple is `"76"`. |
| `service_data` | An object: the service UUID to the data as hex. |
| `service_uuids` | The list of service UUIDs. |
| `raw` | The raw advert as hex, or `null` when the scanner gives none. |
| `connectable` | The `connectable` value of the scanner. |
| `time` | The advert time as Unix seconds, with milliseconds. habluetooth keeps a monotonic time. The integration converts it to the wall clock at the poll. |
| `identity` | The resolved private address: `{"id", "name"}`, or `null`. |

### Private addresses

The Private BLE Device integration resolves addresses in its own callback.
It does not change the scanner tables. So the tap reads the IRK of each
`private_ble_device` config entry (`entry.data["irk"]`, hex) at each poll.
A random resolvable address has `01` in the top two bits of its first
octet. For each such address, the tap tries each IRK with
`bluetooth_data_tools` (`get_cipher_for_irk`, `resolve_private_address`).
It caches the result of each address, also no match. A change of the IRK
set clears the cache. So an IRK added or removed applies at the next poll,
with no restart.

`identity.id` is `irk-` and the first 16 hex characters of a SHA-256 hash
of the IRK. The link never carries the IRK itself. `identity.name` is the
title of the config entry.

### The app end

The app keeps the records in the radio store (TASK-254.2, design section
6): raw records for the raw window and minute rows for the long window, in
a separate SQLite file, with a disk cap and a memory cap. The handler of
`radio_records` only appends the message to a bounded buffer of the store
and answers `{}`. When the buffer is full, the store drops the records and
counts them. When the last link connection closes after records came, the
store opens a gap row (`link_down`). The next records close it. So a read
shows the time without data. `GET api/diagnostics` shows the settings and the counts
(`docs/api.md`). The `radio` options of the app also hold the store
settings; the app does not send them to the integration. The option
`max_pairs` of TASK-254.1 is not used any more. The app still accepts it.

## Config files

Revision 27 (TASK-300). The app reads and changes the config files of HA through the
integration. `design-machine.md` section 5.20 gives the rules for the agents.

**The option.** "Allow hagent to read and change config files" is an option of the hagent
entry in HA: Settings > Devices & services > hagent > Configure. It is off by default.
The integration sends its state after each `hello` and after each change:

```json
{"type": "config_files_state", "allowed": true, "boot": "<ID>"}
```

`boot` is an ID of this start of HA. The app sees a restart of HA from a new `boot`. The
integration sends the message only to an app of revision 27 or later.

**A question.** The app sends `{"type": "config_files", "id": "<text>", "op": "<op>",
...}`. The integration answers one time with `{"type": "config_files_result", "id",
"ok": true, "data"}` or with `"ok": false` and `"error": {"code", "message"}`. The answer
gets no response.

| `op` | Fields | `data` |
|---|---|---|
| `list` | none | `{"files": [{"path", "size", "modified"}], "truncated"}` |
| `read` | `path` | `{"path", "content", "digest"}` |
| `check` | `files` | `{"reload", "restart", "unused", "unchecked", "no_undo", "files": [{"path", "old", "new"}]}`. `old` and `new` are the contents, or `null` for no file. It writes nothing. |
| `write` | `operation`, `files`, `undo`, `no_undo` | One of the states below, with `boot`. |
| `status` | `operation` | The state of this write, with `boot`. It also works while the option is off. |

A write has one of these states:

| `state` | Meaning |
|---|---|
| `done` | All files have the new content. The data has `written_at_boot`, `reload`, `restart`, `unused`, `unchecked` and `no_undo`. |
| `refused` | The write changed no file. The data has `code` and `message`. With the code `undo_changed`, it also has the new `no_undo`. |
| `cut` | Another program changed a file during the write. This file keeps its content. The others have the old content. The data has `code` and `message`. |
| `pending` | The write started, and nobody knows its end yet. The app asks again. |
| `running` | The write waits or runs. |
| `unknown` | The write never started. |

- Each of `files` is `{"path", "base", "content"}`. `base` is the SHA-256 of the
  content that the app expects, or `null` for no file. `content: null` deletes the file.
- `operation` is an ID of the app for one write. The integration does each operation
  at most one time. It keeps the results of the last 50. So the app can ask with `status`
  after a lost answer.
- `no_undo` says why an undo of the change cannot work, or it is `null`. `check` finds it.
  `write` sends back what the person saw. When the integration finds another value then, it
  writes nothing (`undo_changed`).
- `undo: true` marks an undo. It gets the same checks, but it needs no undo of its own. A
  file that comes back gets the mode and the owner that it had before `write` deleted it.
- `check` loads only integrations that are set up in HA. `unchecked` names the others.
  `write` loads each integration.
- The integration does not trust the app. It checks the option, each path, each
  content and each size again. `docs/config-file-rules.json` has the cases for both
  sides.
- A write compares each file with `base`, checks the configuration, and compares the
  files again. Then it writes all files or none. The files of the journal and the results
  are in `.storage/hagent_files`.
- The journal on the disk is the only truth about a write that did not end. The integration
  tries to end it at the next question, at the next write and at the next start of HA. No
  other write starts before that. When the integration cannot write the change, it puts the
  old content back. The repair issue `config_files_cut` tells a person to look at the files
  when the state is `cut`, or when HA started with a part of the change.

The codes are `bad_message`, `bad_path`, `busy`, `changed`, `check_failed`,
`closed_include`, `closed_path`, `cut`, `failed`, `invalid`, `not_found`, `option_off`,
`too_large` and `undo_changed`.

## The true last_reported

Revision 28 (TASK-303). `last_reported` is the time of the last report of an entity. It
also moves when the entity reports the same value again. HA makes the JSON text of a
state one time for each update. A report with the same value changes only the time in the
`State` object of HA. Thus `get_states` gives an old time. The integration runs in the
process of HA, so it reads the true time from the objects.

The app asks only while the setting `true_last_reported` is on (`docs/api.md`,
"Settings"). The setting is off by default.

**A question.** The app sends `{"type": "last_reported", "id": "<text>", "since":
<time>}`. A time is a number of Unix seconds of the clock of HA. `since` is `null` or the
`started` of an earlier answer.

**The answer.** The integration sends one or more parts:

```json
{"type": "last_reported_result", "id": "<text>", "started": 1767254700.5,
 "rows": [["sensor.hall_temperature", 1767250800.125, 1767254695.75]],
 "done": true}
```

- `started` is the time at the start of the read. It is the same in each part.
- Each row has the entity ID, `last_updated` and `last_reported`. The answer has a row
  only for an entity with a `last_reported` at or after `since` that differs from its
  `last_updated`. For each other entity, the app already has the right time.
- A part has at most 1,000 rows. That is about 80 KB with entity IDs of 40 characters.
  The last part has `"done": true`. The parts get no response.
- The integration reads 500 states in one step. HA does its other work between two steps.
- The integration does one read at a time. A new question ends the read of the old one, and
  the old question gets no more parts. A read also ends when the link closes.
- With `since` `null`, or later than the clock of HA, the integration uses no `since`.

**The use in the app.** The app asks when the setting goes on, after each new link, after
each new load of the states, and then every `states.report_refresh_seconds` (300 by
default).

- The app takes a time only for the same `last_updated` as in its state cache, and only a
  later time. The time never moves back. When the setting goes off, a time that moved
  stands still until the entity changes or the app starts again.
- A newer time wakes no agent, makes no event and writes nothing to the database. The
  scope of an agent decides which states it reads, as before.
- A row can come before the event of its update. The app then uses the same `since` in
  the next question, so it loses no report.
- `since` is `null` after a start of the app, a new link and a new load of the states.
- With an older integration or no link, the app sends no question. It reads
  `get_states` as with the setting off. `GET api/integration/state` says why. An older app
  sends no question, so a new integration sends nothing.

A true `last_reported` proves only that an integration in HA wrote the state. A gateway
can write the last value of a dead device again. After a start of HA, the time is the
time of that start.

## Messages from the app

| Type | When | Fields |
|---|---|---|
| `hello` | Once, after the upgrade. | See above. |
| `agent` | An agent is created or changed, an invocation starts or ends, a managed output of the agent changes, the status of a machine agent gets a new value (a chat event alone sends nothing), or the periodic refresh runs (every 300 seconds by default). Revision 10: one more message can follow the end of an invocation, at most 10 seconds later, with fresh durations (see below). | `agent`: the agent snapshot. |
| `agent_removed` | The user deleted the agent. | `agent_id`. |
| `output_event` | Revision 21. An agent wrote an event output. | See "Event outputs". |
| `approval_delivery` | Revision 7. The approval delivery problems changed. | `problems`: the list of problems (see "Approval delivery"). |
| `credit` | Revision 12. The low state of the credit balance changed. | `credit`: the credit object (see "Credit balance"). |
| `spend` | Revision 25. The spend comparison changed. | `spend`: the spend object (see "Spend comparison"). |
| `database` | Revision 13. The large state of the database size changed. | `database`: the database object (see "Database size"). |
| `installation_budgets` | Revision 14. The list of spent installation budgets changed. | `installation_budgets`: the list (see "Installation budgets"). |
| `radio` | Revision 18. The settings of the radio tap changed. | `radio`: the settings object (see "Radio tap"). |
| `result` | Each invocation ends, also one that no command waits for. | `delivered`, `result`. |
| `config_files` | Revision 27. The app asks about the config files of HA. | See "Config files". |
| `last_reported` | Revision 28. The app asks for the true report times. | See "The true last_reported". |
| `response` | The answer to one command. | See "Responses". |

Revision 10 (TASK-153). The start and the end of an invocation (a **run
mark**) send the `agent` message of the agent at once, as before. The
fields `status`, `running` and `last_result` are always current. The app
reads the duration field (`last_invocation`) at most once
in each `link.agent_update_seconds` (default 10 seconds). Inside the
interval, a snapshot holds the durations of the last read. A run mark
inside the interval adds one more `agent` message at the end of the
interval. That message holds the fresh durations. So an agent that runs
every few seconds does not fill the HA recorder with duration changes. A
change of the definition reads the durations again at once. The `result`
message is never delayed.

`result.result` holds the response data of design section 9.2 and the
field `agent_id`. If `delivered` is false, the integration fires the HA
event `hagent_result` with `result.result` as the event data. If
`delivered` is true, the caller already has the result, and the
integration does nothing.

The app can send the `result` message of an invocation before the
`response` of the same `invoke` command.

## Commands

Each command has `type` and an integer `id`. The integration chooses the
`id`. The app runs the commands at the same time, so the responses can
arrive in another order. `output_event_result` is no command: it answers an
`output_event`, its `id` is a text, and it gets no response (see "Event outputs").
`config_files_result` and `config_files_state` are no commands too (see "Config files").

### invoke

```json
{"type": "invoke", "id": 1, "agent_id": "<ID>", "source": "invoke",
 "text": null, "data": {}, "conversation_id": null,
 "result_schema": null, "attachments": [], "caller": {},
 "wait": true, "timeout": 30, "on_timeout": null, "inbox": null,
 "result_key": null}
```

| Field | Content |
|---|---|
| `agent_id` | Required. The agent. |
| `source` | `invoke` (default), `ai_task`, `ai_task_evaluate` or `assist`. |
| `text` | Optional text. The agent receives it as `text` in the caller data. |
| `data` | Optional caller data, as an object. |
| `conversation_id` | Required for `assist`. Each conversation has its own queue. |
| `result_schema` | Optional JSON schema with `"type": "object"`. It replaces the result type of the definition for this invocation. |
| `attachments` | Optional list of `{"name", "mime_type", "data"}`. `data` is base64. |
| `caller` | Optional metadata of the caller, for history only. The app does not check it. |
| `wait` | `true` (default): answer with the result. `false`: answer at once. |
| `timeout` | The longest wait in seconds, from 0 to 3600. The default is 30. |
| `on_timeout` | `cancel` or `continue`. The default is `cancel` for agents that list control entities (`tools.ha.control.entities`) and `continue` for other agents. |
| `inbox` | Revision 19 (TASK-266.2). Only for the source `invoke`. The inbox of the machine agent that gets the invocation: 1 to 64 characters of `a-z`, `0-9`, `_` and `-`, the first one a letter or a digit. `null` or no field means `default`. An app before revision 19 ignores the field, so the integration sends it only to an app of revision 19 or later. For an older app, the action fails. |
| `result_key` | Revision 26 (TASK-293.4). Not for `assist`. The name of the question: 1 to 200 characters. The on-failure result `last_result` then answers only with a result of the same agent, source and key (design section 9.7). `null` or no field: no key. The AI Task entity sends the name of the task. An app before revision 26 ignores the field. The action `hagent.invoke` with a key fails for such an app. |

Attachment rules:

- The app accepts these types: `image/png`, `image/jpeg`, `image/gif`,
  `image/webp`, `application/pdf`, `text/plain`, `text/markdown`,
  `text/csv` and `application/json`.
- The sum of the sizes of one invocation must not exceed 8 MiB. The
  integration reads the file size before it reads a file. It reads only
  regular files.
- The model receives images and PDF files as binary parts. It receives
  text files as text, marked as data, not instructions.
- The caller data gets `attachments`: the name, the type and the size of
  each file.

The response data:

- `wait` is false: `{"invocation_id": "<ID>", "status": "queued"}`. If the
  router refuses the invocation at once (for example `agent_off`), the
  data is the result instead.
- The invocation ends in time: the response data of design section 9.2:
  `invocation_id`, `status`, `result`, `writes`, `path`, `cost_usd`, and
  `rule_id`, `rule_version`, `fallback_reason` and `error` when they apply.
- The timeout expires with `continue`:
  `{"invocation_id": "<ID>", "status": "running", "timed_out": true}`. The
  result comes later in a `result` message with `delivered` false.
- The timeout expires with `cancel`: an error response with the code
  `timeout`. The app cancels the invocation. Its `result` message has
  `delivered` true.

An `invoke` with the source `assist` for an agent whose definition does not
allow Assist gets the router code `assist_off`. The integration adds a
conversation entity only for agents that allow Assist. The app checks the
definition too, because the app owns it.

A response with `success` true can still hold `status` `error`, for
example with the router codes `agent_not_found`, `agent_off`,
`assist_off` or `queue_full`. The integration turns such a result into an HA error.

### cancel

```json
{"type": "cancel", "id": 2, "invocation_id": "<ID>"}
```

The app cancels a queued or running invocation. The response data is `{}`.
The error code `not_found` means that no queued or running invocation has
this ID.

### set_enabled

```json
{"type": "set_enabled", "id": 3, "agent_id": "<ID>", "enabled": false}
```

The app turns the agent on or off. The response data is
`{"enabled": false}`. The app then sends an `agent` message.

### input

Revision 4. A managed input changed in HA.

```json
{"type": "input", "id": 5, "agent_id": "<ID>", "key": "too_cold",
 "value": null, "user_id": "<HA user ID>", "user_name": "<name>",
 "context_id": "<HA context ID>"}
```

| Field | Content |
|---|---|
| `agent_id` | Required. The agent. |
| `key` | Required. The key of the input. |
| `value` | The new value: `null` for a button, an option for a select, a number for a number, a text for a text, `true` or `false` for a switch. Revision 21 adds more forms (see "Kinds of revision 21"), and revision 22 adds the patch of a light. An object has at most 64 KiB as JSON. |
| `user_id` | The HA user who acted, or `null` for a change without a user (an automation). |
| `user_name` | Revision 20. The name of this user in HA, or `null`. An older integration does not send it. The app makes it one line of at most 100 characters. It drops a name with no `user_id`. |
| `context_id` | The HA context ID of the change, or `null`. |
| `unit` | Revision 23 (TASK-279). Only for a `number`, and for a `climate` patch with a temperature: the unit of the number or of the temperatures as the snapshot of the integration named it, or `null` for no unit. An older integration does not send it. An app before revision 23 ignores it. |

The app does this:

1. It checks the agent, the key, the value and the rate against the stored
   spec. It never trusts the integration. An unknown agent
   fails with `agent_not_found`. A `unit` that is not the unit of the input
   fails with `unit_changed`: the agent changed the unit while the command
   was on its way. The app then stores nothing, and the agent gets no item.
   Two spellings of one unit at one scale are equal (for example `m3` and
   `m³`). A command without `unit` has no such check.
2. It answers `{"status": "unchanged"}` when the input already has the
   value. The agent gets no item. A press of a button is never unchanged.
3. It checks that the inbox of the input has room.
4. It stores the value, the time, the user and the context ID. Then it gives
   the change to the router with the source `input`. The agent gets one inbox
   item (`design-machine.md` section 5.7.6).
5. It waits until the item is in the inbox, for at most 5 s. Then it answers
   `{"invocation_id": "<ID>", "status": "queued"}` and sends an `agent`
   message. A change that needs more time waits in the queue of the router.

When a step fails, the app keeps the old value, and the agent gets no item.
The command fails, and the integration raises an HA error. So HA shows the
person that the agent did not get the change.

An app before TASK-255.4 answers differently when the router refuses the
invocation at once: the data is the result, and the value stays stored. The
integration raises an HA error for a result with the status `error` or
`cancelled`.

### output_image

Revision 21. The integration asks for the bytes of an image output. See "Image outputs".

### radio_records

Revision 18. The radio tap sends new records. See "Radio tap" for the
fields. The response data is `{}`. A message with another `source`, or
with `scanners` that is not a list, gets the error code
`invalid_message`. The app drops each record without a text `address`, an
integer `rssi` or a number `time`, and counts it.

### ping

`{"type": "ping", "id": 4}`. The response data is `{}`.

## Responses

```json
{"type": "response", "id": 1, "success": true, "data": {...}}
{"type": "response", "id": 1, "success": false,
 "error": {"code": "<code>", "message": "<text>"}}
```

Error codes of the link:

| Code | Meaning |
|---|---|
| `invalid_message` | The command is not valid. A frame that is not JSON, or has no integer `id`, gets this code with `id` null. |
| `unknown_command` | The `type` is not known. |
| `timeout` | An `invoke` command timed out with `on_timeout: cancel`. |
| `not_found` | `cancel` found no invocation. |
| `agent_not_found` | `set_enabled` or `input` found no agent. |
| `unknown_input` | `input` named a key that the agent does not have. |
| `invalid_value` | `input` sent a value that the spec of the input does not permit. |
| `agent_off` | `input` named an agent that is off. |
| `unit_changed` | `input` sent a number or a temperature in a unit that the input has no longer (revision 23). |
| `rate_limited` | `input` passed the limit of changes in 60 s (`guardrails.max_output_changes`). |
| `inbox_full`, `queue_full` | 200 changes of inputs wait for the agent, so `input` found no room. |
| `harness_unavailable`, `runtime_unavailable`, `unavailable` | `input` came while the machine harness or the input store does not run, or the item did not get into the inbox. |
| `not_running` | The router is not running, for example while the app stops. |
| `internal_error` | An unexpected error. The app log has the details. |

## Behaviour of the integration

- The integration loads its config entry also when the app is down. The
  connectivity sensor on the hagent device is then off.
- After a failure, the integration connects again with back-off: 1 second
  at first, then twice as long each time, at most 60 seconds. The back-off
  starts again at 1 second only after a connection that stayed open for 60
  seconds. A connection that drops sooner counts as a failure.
- When the app refuses the secret (HTTP 401), the integration starts the
  re-authentication flow of HA (TASK-293.15). HA shows a repair issue, and the
  flow asks for the new secret. The integration still tries the old secret with
  the back-off. When the app takes it again, the flow goes. The flow keeps the
  config entry and its entities.
- A `hello` needs an `installation_id`, a text that is not empty. Without it, the
  integration closes the link and changes nothing: a protocol error.
- The integration takes a `hello` only from the installation of its config
  entry. When the `installation_id` is another one, it closes the link and changes
  nothing in HA. It raises one HA repair issue (`another_app`, severity error),
  and tries again with the back-off. The issue goes when the link opens or stays
  down for another reason, and with the config entry. To use the other
  installation, the user removes the entry and adds the integration again. The
  flow for a new secret refuses another installation in the same way.
- One function of the config flow writes an entry, for the new secret and for "Add
  integration". It writes only when the entry is still the same as before the check
  of the app. It also refuses a host and port that another entry has.
- When the link drops, each command that waits for a response fails at
  once. The agent entities become unavailable. `hagent.invoke`, AI Task
  calls and Assist messages fail with an error until the link is open
  again.
- After a connect, the integration applies the `hello` first. Only then do
  the entities become available, so no entity shows a value from before the
  drop as a live state. The connectivity sensor turns on after them.
- The integration adds, changes, moves and removes only the entities of its own
  config entry. Two entries can have the same agent IDs, because one install
  can be a copy of the other (TASK-292.21). The entity registry of HA says
  which entry has an entity. This also applies to a disabled entity, and while
  the other entry is not loaded. The integration logs a warning for each entity
  that it does not add.
- The integration waits for an `invoke` response for `timeout` plus 10
  seconds. The app answers first with its own timeout result.
- `hagent.invoke` sends `data` as JSON. A date, a time and a date with a time
  become ISO 8601 texts. The action refuses a value or a key that JSON cannot
  hold, before it sends a command. It also refuses the numbers NaN and infinity,
  and two keys that are the same JSON text, for example `3` and `"3"`.
- The sensor "Cost today" has the state class `total` and starts at 0 each
  budget day. With `cost_day_start` (revision 24) as `last_reset`, HA starts a
  new cycle each day, so the sum of its long-term statistics grows by the spend
  of each day. With an older app, the sensor has no `last_reset`.
- HA also takes the first `last_reset` after a state without one for a new
  cycle, and adds the full value again. So a budget day never gets a
  `last_reset` after the sensor showed a value of that day without one. After an
  update of the app or of the integration, and for a new agent, the first
  `last_reset` comes with the next budget day.
- The conversation entity of an agent goes when a snapshot does not allow
  Assist. This also applies to an agent that stopped Assist while HA did not
  have the entry loaded.
- HA limits a state to 255 characters. The last-result sensor cuts its
  state. Its attributes hold the full `last_result` object.
- Managed output entities follow the rules in "Managed outputs".
- A snapshot with a non-empty `blocked` list raises one HA repair issue
  for the agent. Only an older app sends the field (`code_agent_blocked`, severity warning since TASK-82.4: a
  notification only). The issue shows
  the count of blocked fingerprints, not their text: agent code controls
  the text, and HA shows the issue as Markdown. An empty list, an
  `agent_removed` message, a `hello` without the agent and the removal of
  the config entry remove it. A snapshot without the field changes no
  issue.
- Spent budgets (revision 5, TASK-131). A snapshot with an `agent` item in
  `budgets` raises one HA repair issue for the agent
  (`agent_budget_spent`). A snapshot with an `installation` item raises
  one HA repair issue for the installation
  (`installation_budget_spent`), also when more agents report it. Both
  have severity warning: a notification only. The issue shows the budget,
  the spend and the reset time. The agent issue also says that chat
  messages and compactions that a person starts still run (operator turns,
  TASK-142), and that their cost counts toward the budget. A snapshot whose list has no such item
  removes the agent issue. The installation issue goes when no snapshot
  reports it. An `agent_removed` message, a `hello` without the agent and
  the removal of the config entry remove the issues too. A snapshot
  without the field changes no issue. After a `hello` with the field
  `installation_budgets` (revision 14), the `installation` items of the
  snapshots raise no issue, and the integration removes the single
  installation issue. An `installation_budgets` message has the same
  effect, also after a `hello` without the field.
- Installation budgets (revision 14, TASK-208.6). Each item of
  `installation_budgets` (in the `hello` or an `installation_budgets`
  message) raises one HA repair issue with severity warning. An
  `installation` item raises one issue for its harness
  (`harness_budget_spent`). The issue names the harness, the budget, the
  spend and the reset time, and says that the agents of the other
  harnesses continue. So two spent harness budgets give two issues, each with its own
  numbers. An item that leaves the list removes its issue. The removal of
  the config entry removes the issues. A `hello` without the field changes
  no such issue. The integration also removes the issue
  `no_agent_budget_spent` of an older integration.
- Repository size (revision 14, TASK-66.21). A snapshot with a
  `repo_size` object raises one HA repair issue for the agent
  (`repo_too_large`, severity warning: a notification only). The issue
  names the size and the limit in MiB. `null`, an `agent_removed` message,
  a `hello` without the agent and the removal of the config entry remove
  it. A snapshot without the field changes no issue.
- Approval delivery (revision 7, TASK-138). A non-empty `problems` list (in
  the `hello` or an `approval_delivery` message) raises one HA repair issue
  for the installation (`approval_delivery`, severity error: an approval
  that reaches no approver fails). The issue lists each problem as code
  text, not as Markdown. An empty list and the removal of the config entry
  remove it. A `hello` without the field changes no issue.
- Credit balance (revision 12, TASK-186). A `credit` object with `low`
  true (in the `hello` or a `credit` message) raises one HA repair issue
  for the installation (`low_credit`, severity warning). The issue names
  the balance and the threshold. A `credit` object with `low` false (for
  example after a top-up) and the removal of the config entry remove it.
  `low` null and a `hello` without the field change no issue, so that an
  app restart does not remove the issue before the first read.
- Spend comparison (revision 25, TASK-293.12). A `spend` object with
  `differs` true (in the `hello` or a `spend` message) raises one HA repair
  issue for the installation (`spend_difference`, severity warning). The issue
  names the day, both numbers and the setting. A `spend` object with `differs`
  false and the removal of the config entry remove it. `differs` null and a
  `hello` without the field change no issue.
- Database size (revision 13, TASK-219). A `database` object with `large`
  true (in the `hello` or a `database` message) raises one HA repair issue
  for the installation (`database_size`, severity warning). The issue
  names the used size, the file size and the threshold. A `database`
  object with `large` false (for example after a prune) and the removal of
  the config entry remove it. `large` null and a `hello` without the field
  change no issue.

## HA features

| HA feature | Link use |
|---|---|
| `hagent.invoke` action | `invoke` with the source `invoke`. The action targets one agent device, or one entity of an agent device. |
| AI Task `GENERATE_DATA` | `invoke` with the source `ai_task`. `text` is the task instructions. `data.task_name` is the task name. A task structure becomes `result_schema`. The app checks the result against it with the safe validator. A `pattern` uses the ECMA-262 syntax with no look-around, no back-references and no `\Z`, and `$` matches only at the end of the text. A structure with a `vol.Match` pattern in Python syntax that uses one of these features fails with `invalid_schema`. |
| AI Task `SUPPORT_ATTACHMENTS` | The integration reads the attachment files and sends them in `attachments`. |
| AI Task `EVALUATE` | `invoke` with the source `ai_task_evaluate`. `data` holds `task_name`, `questions` and `state`. `result_schema` asks for one answer for each question. HA Core 2026.11 adds this feature. On an older HA Core, the entity does not offer it. |
| Enabled switch of an agent | The entity checks the user of the action before it sends `set_enabled` (TASK-292.33). |
| Conversation entity | `invoke` with the source `assist` and the HA conversation ID. |
| Enabled switch | `set_enabled`. |
| Managed input entities | `input`. |

## Who can call an agent

An agent can have more rights in HA than the HA user who calls it. An agent
with the `admin` level or a wide scope can call admin actions such as
`homeassistant.restart`. So the integration applies the rule of HA admin
actions to each call that reaches the link:

- A call without an HA user can invoke an agent. Automations and scripts
  that no user starts make such calls. A voice satellite also makes such
  calls when its pipeline runs without a user.
- A call by an admin user can invoke an agent.
- A call by any other user fails with `Unauthorized`. The integration does
  not send an `invoke` command to the app.

The rule has one exception: a managed input (revision 4). Each HA user
who may use the entity may change it, also a user who is not an admin.
The reasons:

- The agent itself defines the input for people, for example a comfort
  report button for each member of a household.
- The change is a bounded value: a press, an option, a number in a range,
  a text of limited length, or on and off. The app checks it against the
  spec of the input.
- The change goes to an inbox of the agent as data, not as a request. The
  agent decides what to do with it.
- An input gives no right in HA. Each HA call of the agent still passes the
  check of its scope.

An agent must know this when it defines an input: any person who can open
the dashboard can change it. An agent that needs a certain person checks
`user_id`. The value and the name of the user are data, not instructions. An
agent that shows them to its model must mark them as data.

The rule applies to these HA features:

| HA feature | How the integration applies the rule |
|---|---|
| `hagent.invoke` action | HA registers it as an admin action (`async_register_admin_service`). HA itself refuses the call. |
| AI Task entity | The `ai_task.*` actions belong to HA Core, so the integration cannot make them admin actions. The entity checks the user of the call context before it sends the task. |
| Conversation entity | The entity checks the user of the message context. For a user who is not an admin, Assist shows an error. |

A script inherits the context of the user who starts it. Thus a script
that a non-admin user starts also fails when it calls an agent, or when it turns
an agent on or off. A non-admin user cannot use Assist with a hagent agent.

In the prompt, the app shows `text` on its own line as the request. It
marks the other caller data as data, not instructions (design section 19).
This mark does not replace the rule above: a model can still follow text
in the data.

## Seam for phone notifications

Task-16 sent approval notifications from the app, through
`MobileAppNotifier`. TASK-159 removed the approvals. The pin notices
(TASK-158) use the same phone lookup (`pins/phones.py`). The app cannot read the HA user or the webhook ID of a
phone registration. A later version of the link can add a command from the
app to the integration, for example `notify`, so that HA Core sends the
notification to the registrations of an HA user. The pin notifier then
uses this command. The
messages `output_event` and `config_files` have the form of such a command.

Such a command also removes the limit of two registrations with one device
name (TASK-138). The legacy service `notify.mobile_app_<name>` goes to one
of them only, and the app cannot see which one. So the app refuses that
service and logs the problem. The integration can read
the HA user and the webhook ID of each registration, and it can address
one registration with `notify.mobile_app` and `target`.

## Version changes

An integration closes the link when `protocol` is not the number that it
knows. A new protocol number therefore stops every older integration.

- A change that an old integration cannot read needs a new protocol
  number.
- A change that an old integration can ignore keeps the protocol number
  and raises `revision`. New optional fields and new message types are
  such changes. The integration ignores fields and message types that it
  does not know.
- A new integration accepts an app of an older revision. It reads each new
  field only when the app sends it.

| Revision | Change |
|---|---|
| 1 | The first version. The `hello` message has no `revision`. |
| 2 | Managed outputs: `hello.revision`, the snapshot field `outputs`, and the `agent` message after each output change (task-64). |
| 3 | Blocked fingerprints of code agents: the snapshot field `blocked` (TASK-66.8.1). |
| 4 | Inputs of an agent: the snapshot field `inputs`, the command `input` and the error codes `unknown_input` and `invalid_value` (TASK-83). |
| 5 | Spent budgets: the snapshot field `budgets` and its repair issues (TASK-131). |
| 6 | Managed devices: the snapshot field `devices` and the output field `device` (TASK-137). |
| 7 | Approval delivery problems: the `hello` field and the message `approval_delivery`, and their repair issue (TASK-138). Since TASK-159 the list is always empty. |
| 8 | Shadow mode: the snapshot of a code agent in shadow mode holds its `outputs` and `devices` as in live mode (TASK-150). No new field. |
| 9 | Output attributes: the output field `attributes` (TASK-152). |
| 10 | Run durations: the snapshot fields `last_invocation` and `last_turn`, and at most one read of the durations for each agent in each 10 seconds (TASK-153). |
| 11 | Open pins of code agents: the snapshot field `pins` (TASK-158). |
| 12 | Credit balance: the `hello` field and the message `credit`, and the repair issue `low_credit` (TASK-186). |
| 13 | Database size: the `hello` field and the message `database`, and the repair issue `database_size` (TASK-219). |
| 14 | Installation budgets and repository size: the `hello` field and the message `installation_budgets`, the snapshot field `repo_size`, and the repair issues `harness_budget_spent`, `no_agent_budget_spent` and `repo_too_large` (TASK-208.6, TASK-66.21). |
| 15 | No budget of the calls of no agent: `installation_budgets` has no item with the scope `no_agent`, and the repair issue `no_agent_budget_spent` is gone (TASK-231.6). |
| 16 | Status of a machine agent: the agent status values `stopped` and `unavailable` (TASK-210.9). |
| 17 | JSON output attributes: an output attribute value can be a list or an object, and the bounds are the bounds of HA (TASK-253). No new field. |
| 18 | Radio tap: the `hello` field and the message `radio`, and the command `radio_records` (TASK-254.1). |
| 19 | The inbox of an invocation: the field `inbox` of the command `invoke` (TASK-266.2). |
| 20 | Inputs of machine agents: the input field `device`, the field `user_name` of the command `input`, and its error codes `agent_off`, `rate_limited`, `inbox_full`, `queue_full`, `harness_unavailable`, `runtime_unavailable` and `unavailable` (TASK-271). |
| 21 | More kinds of outputs and inputs, and more options of each kind: the header `X-Hagent-Integration-Revision` (TASK-272). See "Kinds of revision 21". |
| 22 | The input `light` (TASK-275). See "The light of revision 22". |
| 23 | The field `unit` of the command `input` for a number and for the temperatures of a climate (TASK-279). |
| 24 | The start of the budget day: the snapshot field `cost_day_start` (TASK-292.36). |
| 25 | Spend comparison: the `hello` field and the message `spend`, and the repair issue `spend_difference` (TASK-293.12). |
| 26 | The field `result_key` of the command `invoke` (TASK-293.4). |
| 27 | Config files: the messages `config_files`, `config_files_result` and `config_files_state`, and the repair issue `config_files_cut` (TASK-300). |
| 28 | The true `last_reported` of the states: the messages `last_reported` and `last_reported_result` (TASK-303). |
