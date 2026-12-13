- HA permissions per target (TASK-248.1): `tools.ha` has a `read` scope, a
  `control` scope, `services` (`any` and an `allow` list) and `admin`. An
  agent can now read the whole home and control a few entities. Control
  implies read. The field `outputs` goes: its entities are control
  entities now. The app converts each old definition when it loads it
  (stored versions, the API and `agent.toml`), and new saves store the new
  form. The API accepts the old form for a transition. A test compares the
  old and the new scope check on generated definitions: the decisions are
  the same, except for some calls on old outputs (design section 8).
- A grant of a harness request no longer raises the level: it controls
  only the granted targets. The undo of a level rise from before this
  change ends with `conflict`.
- The /permissions panel of a machine agent shows the HA access in the
  new form, but its HA edits are off until TASK-248.3. The peer and the
  network edits still work.
- An indirect service that an old control list names exactly (for example
  `homeassistant.turn_on`) now also acts on the former outputs of the
  agent. Remove the name from `services.allow` to stop it.
- An agent with no control target can always call the built-in data-only
  services (for example `weather.get_forecasts`) on its read targets, with
  any `services` value.
- A parent with `services.any` permits an exact name of a direct service
  in a sub-agent, so most stored sub-agents keep working. A sub-agent with
  old outputs and no services list, under a parent with a list, still
  fails with `exceeds_parent` until TASK-248.2.
- The /outputs panel of a machine agent lists the HA entities of
  `tools.ha.control.entities`.
- A rollback after the first save in the new form needs a restore of the
  database backup.
