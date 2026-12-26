# Let agents define each useful kind of HA entity

## Context and Problem Statement

ADR 2026-11-26 "Let agents define their own output entities" gave agents a
read-only `sensor` and `binary_sensor`. TASK-271 added inputs: `button`,
`select`, `number`, `text` and `switch`. Agents need more:

- A thermostat has a mode, two temperatures and a preset. With one input for each
  part, HA shows no thermostat, and voice control does not work.
- A list of tasks, a doorbell press, a picture and a position do not fit in a
  sensor.

These kinds break two rules of the first design. The value of an entity was one
simple value, and a write of the same value was no change.

### Terms

| Term | Meaning |
|---|---|
| Output | An HA entity that shows a value of the agent. |
| Input | An HA entity that a person changes. The agent gets each change. |
| Patch | An object with only the fields to change. |
| Snapshot | The link message with the full state of one agent. The app sends only the newest one. |

## Decision

Add the inputs `date`, `time`, `datetime`, `climate`, `fan` and `todo`, and the
outputs `event`, `image`, `device_tracker`, `fan` and `todo`. `docs/ha-entities.md`
lists each option, and the reason for each option that is not there.

- **One place makes the new value.** A change of a `climate` or a `fan` is a patch. A
  change of a `todo` is one operation. The app applies it to the stored value under
  one lock for each agent. So two changes of different fields both stay.
- **A person owns the targets.** A report of the agent, for example the measured
  temperature, is a patch too. It does not touch a target that a person set. A write
  of a full to-do list needs the time of the last read. The app refuses an old one
  with `conflict`.
- **An event is a message, not a state.** A snapshot can replace an older one, so it
  can lose an event or show it two times. The app sends each event one time in its own
  message and waits for an answer. It stores the event after HA took it. It never
  sends an event again: a second press of a doorbell is worse than an error.
- **The bytes of an image stay in a file.** The snapshot holds the hash. HA asks for
  the bytes when it needs them. The app reads the type from the bytes and permits
  PNG, JPEG, WebP and GIF.
- **A pattern has a small grammar.** HA runs the pattern of a `text` in its event
  loop. A bad pattern can stop HA for minutes. So the app permits at most two parts
  with a variable count, and no groups.
- **Some data stays out of the records.** The write history holds no position and no
  text of a to-do list. The inbox table, the traces and the management API hold no
  password.
- **The link stays at protocol 1.** It gets revision 21. The integration sends its
  revision in a header. The app leaves out the new kinds for an older integration, so
  the other entities stay.

Trade-offs:

- An agent gets `delivery_unknown` when HA does not answer in 5 s. The event can have
  fired or not. The agent must decide.
- An image is not there after a restore of only the database. The agent sends it again.
- The pattern refuses some useful expressions, for example two alternatives.

## Alternatives Considered

- **A full value for each change of a climate.** It needs no patch rules. But two
  people who change two fields at the same time then lose one change.
- **A counter in the snapshot for events.** It needs no new message. But the snapshots
  coalesce, so HA would miss events or fire them after a reconnect.
- **A queue that sends an event again.** No event gets lost. But an old event then
  fires late, and a lost answer makes a second event.
- **Image bytes in the snapshot.** It needs no command. But 4 MiB would go over the
  link at each change of another entity.
- **A time limit for a pattern.** The Python module `re` cannot stop a match, and HA
  Core runs the match itself.
- **An open pass-through of HA options.** It is less code. But an agent could then set
  options that make a browser load a URL, or that stop the entity in HA.

## More Information

- Extends ADR 2026-11-26
  ["Let agents define their own output entities"](2026-11-26-let-agents-define-their-own-output-entities.md).
  Its rules of ownership and its limits stay.
- `docs/link.md`, "Kinds of revision 21", has the messages and the values.
- `docs/design-machine.md` sections 5.3 to 5.3.2 have the routes.
- Revisit the read-only kinds when HA adds a new kind that shows a value.
