# Keep the registry snapshot during a burst of changes

## Context and Problem Statement

The scope check decides if an agent can use an entity. A scope can name areas, devices, floors
and labels, so the check needs the HA registries. The app holds a copy of them. Before this
decision, each registry event made the whole copy stale, and each check failed until a new load
ended with no event in between. An integration that changes one entry each 300 ms can go on for
minutes. In that time no load was good, and all agents stopped, also for entities that did not
change.

A wrong permission is much worse than a refusal, because the app has administrator access to HA.

### Terms

| Term | Meaning |
|---|---|
| Entry | One entity, device, area, floor, label or service of HA. |
| Snapshot | The copy of all entries that the app uses for the checks. |
| Load | The six commands that read all entries from HA. |
| In doubt | An entry that HA changed, and that no load shows yet. |
| Stale | The app cannot trust any entry of the snapshot. |
| Basis | The registry view, the definition and the HA connection that a permission was made with. |

## Decision

- **An event puts only its own entry in doubt.** The rest of the snapshot stays in use. A rename
  puts the old and the new ID in doubt.
- **An entry in doubt never gives access.** A membership in a scope counts only when no entry on its
  path (entity, device, area) is in doubt. A call that could depend on an entry in doubt is refused
  with the code `registry_changing`.
- **A target that could gain or lose an entity is refused.** The app does not act on a part of an
  area in silence.
- **The search for entities in the service data also uses the IDs in doubt.** An entry that the app
  only removed would be invisible, and the call would pass.
- **Each load is a full load, and each load that works is used.** Only the entries with an event since
  the start of that load stay in doubt. While changes come, the app waits 1 s between two loads. Only a
  new connection does not wait.
- **The whole snapshot is stale** after a connect, a disconnect, a refused subscription, a failed load
  and an event with no usable ID. All checks that need it then fail, as before. A rename that does not
  name its old ID in both fields of HA counts as an event with no usable ID. So does an update of an
  entity that no load and no event showed. After a connect, no load
  starts before all subscriptions are back: before that, HA can change an entry and the app gets no event.
- **Withheld events wait.** A state change of an entity in doubt goes to the agent after the load, if the
  scope permits it then. After a lost connection, no old event goes out: a list of states starts again,
  and a raw subscription with waiting events ends with an error.
- **A permission counts only for its basis.** A call can wait after its check, for example for the audit
  write. The app compares the basis just before it acts. If the basis changed, the app checks the original
  arguments again, and it refuses a call that would change.
- **One rule for the time of a permission.** A command changes something: nothing may wait between its check
  and the hand-over to the HA connection. A read has its check at the moment when the app takes the data:
  from the state cache, or before each command to HA. Data that was permitted at that moment may reach the
  agent some milliseconds later, also when the permission ends in the meantime. The same holds for an event
  that a trigger or a stream accepted. This is not a leak: the agent could read the data a moment before.
- **A registry list comes from one registry view.** An old list and a new scope together can name a device
  that was never in the scope. If the view changes, the app reads all lists again, 5 times at most.

### Why this is safe

HA sends an event for each change of an entry, and it sends events and answers in order on one
connection. The app notes the events from before the first command of a load until it uses the
result. An entry with no event in that time had one value during the whole load. So all entries that
are not in doubt fit together, although six commands read them.

HA sends no event for an entity when the area of its device changes. The rule about the path covers
this: the device is in doubt, so each entity that gets its area from the device is too.

The time between a change in HA and the arrival of its event stays. It was there before.

### Accepted costs

- During a burst of light changes, `light.turn_on` on an area is refused, also when the changed lights are
  in another area. The event does not say where a light went. A call that names the light works.
- A change of a label also refuses an entity with this label in a scope that names only its area. The app
  keeps one list of touched entities for all ways into a scope. A list for each way permits more, but it
  is a second set of rules that can be wrong.
- An agent whose scope names only entities or domains can get a grant for a named entity while an entry is
  in doubt. This grant needs no registry data.
- In a burst, the app checks most calls twice.
- The members of a group are in the state cache, not in the basis. A change of them during the wait of a
  call does not cause a new check.
- After a new connection, the app builds the list of all states for one machine at a time, in small parts.
  The last machine gets its list later, and the other work of the app goes on.
- An agent sees `registry_changing` for a few seconds after a change of an entity that it uses.
- HA sends no event when only the description of a service changes. The app sees it at the next load.
  This is not new.

## Alternatives Considered

- **Wait for a quiet time before the load.** Rejected: a stream with no end gives no quiet time.
- **Use the old snapshot for some seconds.** Rejected: an entity that left the scope would stay
  permitted.
- **Load only the changed entry.** Faster. Rejected: a second way to build the snapshot must always equal
  the full load, and an error in it is a wrong permission.
- **Remove the entries in doubt from the snapshot.** Simple. Rejected: the search in the service data then
  misses them and permits a wrong call.
- **One lock for the check, the audit write and the command.** Rejected: a slow disk or a slow socket would
  hold back the registry events, and the lock cannot stop a change in HA.
- **Check each answer again before it goes to the agent.** Rejected: there is always one more wait after the
  last check, and the agent could read the same data a moment before.
- **Hold the call until the load ends.** Rejected: it hides the delay from the agent, and calls can pile up.
- **Ignore events that name only fields such as the name or the icon.** It permits more. Not used now: it
  trusts HA to name each changed field.
