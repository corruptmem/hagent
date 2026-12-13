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
