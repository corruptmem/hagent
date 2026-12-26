# Let agents define their own output entities

## Context and Problem Statement

Before this decision, an agent could write only the output entities that
the user listed in its core. The user made each one by hand, usually as an
`input_number` or `input_text` helper. An occupancy agent, for example,
needs one room entity and one zone entity for each person and pet. With
helpers, the user makes each pair by hand, and the agent cannot add a pair
for a new pet.

A helper has a second problem. HA lets any user, automation or agent with
access set a helper. So a helper is not a safe channel for the result of
one agent.

The user decided (2026-11-26):

- Agents create, change and delete their own output entities freely, under
  their own device only.
- A per-agent limit in the core caps the number (default 100).
- Each change goes into the history, as a schedule change does. The user
  can delete each output in the management UI.
- The platforms are a read-only `sensor` (numeric, text or enum) and a
  `binary_sensor`.
- Only the owning agent writes them.

### Terms

| Term | Meaning |
|---|---|
| Managed output | An HA entity that an agent defines with its `self` tools. The hagent integration creates it under the device of the agent. |
| Confirmation | A write of an unchanged value. Only the time of the last write changes. |
| Revision | The number of a change to link protocol version 1 that an older integration can ignore. |
| Own write | A state change that an agent caused. Subscriptions ignore the own writes of their agent by default (design section 12). |

## Decision

A managed output is one more kind of agent state, next to rules,
schedules and subscriptions. It reuses the generic parts:

- **Self tools.** `self.create`, `self.update`, `self.delete` and
  `self.list` take `kind: "output"`. A strict spec model checks the key,
  the name, the platform and the optional fields. The key and the platform
  are fixed, because the HA unique ID (`<agent ID>_output_<key>`) depends
  on them.
- **One value tool.** `output.set` sets several values in one call. It
  belongs to the `self` group, so the executor gives it the scope check,
  the approval check, the audit log and the dry run of every other tool.
- **Rule writes.** A rule write `{output, value}` goes through
  `output.set`. The backtest and the shadow run use the `authorize` step of
  the same tool, so they check a write with the same rules and never store
  it.
- **Update entries.** The state list of the prompt gets the kind
  `output`. The update entries therefore record each definition change.
  The value stays out, so the prompt cache keeps working.
- **Guardrail.** `guardrails.max_outputs` in the core (default 100, at
  most 500). Sub-agents have no outputs, because they have no HA entities.
- **Bounds.** The options of one output have at most 4096 bytes in total.
  A number has at most 255 characters, the HA limit for a state. The
  name, the unit and the options refuse control characters and format
  characters (Unicode classes Cc and Cf, for example bidi overrides). The
  device class must be one that HA Core 2026.10 knows. Each agent changes
  at most 120 values in 60 s. A write past this bound fails with
  `rate_limited` and stores nothing. A confirmation does not count. Only
  a committed change counts. A rule write past the bound ends the
  invocation with the error `rate_limited`, with no next handler and no
  fallback turn, because a fallback turn costs a model call and gets the
  same answer. The automatic rollback does not count such an invocation.
  A create or an update fails with `outputs_too_large` when the link list
  of the outputs of the agent can pass 1 MiB.

The scope rule is absolute. The agent ID comes from the invocation, never
from the arguments. `output.set` and the rule check resolve each key among
the outputs of that agent only, so a key of another agent is unknown. The
integration entity has no service. No other agent, user or automation can
set its value. Other agents read it as a normal HA entity.

The app stores each value, the time of its last change and the time of its
last write (`last_confirmed`), in migration 1380. A confirmation changes
only `last_confirmed`: the app publishes no change event, and HA sees no
state change. The spec is stored as JSON, so that a later optional field,
for example a maximum age, needs no migration.

**Link.** The integration closes the link when `hello.protocol` is not 1.
A new protocol number would therefore stop every installed integration.
The app keeps `protocol: 1` and adds `revision: 2`. Each agent snapshot
gets the field `outputs`: the complete list of the outputs of the agent,
with their values. The app sends the snapshot again after each change. An
old integration ignores the new fields. A new integration changes no
output entity when an app of revision 1 sends no `outputs`.

The app also leaves out `outputs` when it cannot read the outputs of an
agent, for example when the database is locked. An empty list would tell
the integration to delete each output entity, and the user would lose
the entity customisations. The integration of revision 2 then keeps the
last output list of the agent. The app also leaves out `outputs` when the
`outputs` list of an agent is larger than 1 MiB, and when a `hello` is
larger than the 16 MiB frame limit (then for the largest agents first).
A frame larger than the limit would close the link for all agents, again
at each connect. In this case the snapshot has `outputs_withheld: true`.
The integration keeps the entities, but shows them as unavailable, and
the status sensor of the agent gets the attribute `outputs_withheld`. So
HA never shows a frozen value as current. The app logs one error when an
agent goes into this state.

**Own writes.** A value does not go through an HA service call, so HA makes
no context that the app could see. The app therefore makes an HA context
ID (a ULID) for each value write, and gives it to the own-write tracker
of the scheduler. The integration writes the new state with this context.
A subscription of the agent then sees the change as its own write.

**Restore.** The app database holds the value. The integration makes an
output entity only after the first agent snapshot, so it never uses the
HA restore. A restored state could also show the value of a deleted
output that had the same entity ID. Before its first value, an output is
`unknown`. While the link is down, the entity is unavailable.

**Limits.** In these cases the owning agent sees a change of its own
output as an external change:

- A value that the link delivers more than 60 s after the write (the
  time that the own-write tracker keeps an ID). This includes the first
  snapshot after a reconnect or an HA restart: the entity writes the
  stored value with the stored context ID, which the tracker forgot.
- A change of the name, the unit or the icon. HA writes the new
  attributes with a new HA context.
- A spec change that resets the value to `unknown`.

A subscription of an agent on its own outputs therefore needs a
condition that ignores these changes.

## Alternatives Considered

- **HA helpers that hagent creates.** The app has admin access, so it
  could create `input_text` helpers. Any HA user or automation can set a
  helper, so the rule "only the owning agent writes" would not hold. The
  helpers would also live outside the agent device.
- **An HA service in the integration to set a value.** It would make the
  value write an HA service call, with an HA context. Any HA user or
  automation could call it too, and the integration cannot tell the agent
  from another caller. Rejected for the same reason.
- **New link messages for outputs.** Separate `output` and
  `output_removed` messages would send less data per change. The snapshot
  field is smaller to build and to test, and the complete list makes the
  removal of a stale entity simple. The snapshot holds at most 500
  outputs per agent.
- **A new protocol number.** Clean, but it breaks each installed
  integration until the user updates it. A revision gives the same
  information without the break.
- **Outputs in the core.** The core belongs to the user, and the agent
  cannot change it. The user decided that agents change their outputs
  freely, so the outputs are agent state.

## More Information

- Task-64 holds the implementation and the tests.
- `docs/link.md` describes revision 2. `docs/api.md` describes the spec,
  the tools and the routes. Design section 11 describes the behaviour.
- A later task (task-65) adds a maximum age and answer checks on top of
  `last_confirmed`.
- 2026-12-26: extended by ADR 2026-12-26
  ["Let agents define each useful kind of HA entity"](2026-12-26-let-agents-define-each-useful-kind-of-ha-entity.md).
