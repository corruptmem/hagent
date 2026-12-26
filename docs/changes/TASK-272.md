- Machine agents make more kinds of entities in HA (TASK-272). New inputs: date, time,
  datetime, climate, fan and to-do list. New outputs: event, image, device tracker, and
  a read-only fan and to-do list. `docs/ha-entities.md` lists each kind and each option.
- A change of one field of a climate or a fan keeps the other fields. A report of the
  agent never changes a target that a person set.
- The agent gets each change of a to-do list. A write of the full list fails when a
  person changed the list since the last read of the agent.
- Each write of an event output fires one event in HA, also two equal ones. The app
  never sends an event again. The agent gets an error when HA did not take it.
- An image output takes PNG, JPEG, WebP or GIF, at most 4 MiB. The app keeps only the
  newest image. New management route:
  `GET api/agents/{id}/outputs/{key}/image?sha256=<hash>`.
- The existing kinds have more options, for example the entity category, the display
  precision, a pattern and a password mode for a text, and the maker, the versions and
  a link of a device. An output can be unavailable.
- The management API never sends the text of a password input. It sends `value_set`.
- A sensor with the device class `uptime` now takes the time of the start. It never
  worked with a number. A stored number of such a sensor counts as no value. The
  app now refuses a `unit` or a `state_class` for this device class. An agent that sends
  one gets an error (`bad_request`) and must leave it out.
- 200 changes of inputs can wait for each agent. They do not count against
  `concurrency.queue_size` any more.
- The app refuses text with half of a character pair (a lone surrogate) in each value.
- Link revision 21. Update the integration and restart HA to get the new kinds. An
  older integration keeps its entities, and the agent gets the warning
  `integration_too_old`.
