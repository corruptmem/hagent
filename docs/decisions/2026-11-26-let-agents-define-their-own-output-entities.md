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

**Own writes.** A value does not go through an HA service call, so HA makes
no context that the app could see. The app therefore makes an HA context
ID (a ULID) for each value write, and gives it to the own-write tracker
of the scheduler. The integration writes the new state with this context.
A subscription of the agent then sees the change as its own write.

**Restore.** The app value always wins. Before the app sends a value, the
entity shows the state that HA restored after a restart. While the link is
down, the entity is unavailable.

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
