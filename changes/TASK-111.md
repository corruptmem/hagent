- Agents: the Outputs tab replaces the "Changes to HA" tab (TASK-111). It
  lists each managed output with its type and unit, the invocation kinds
  that must write it (TASK-108), the latest value, the time of the last
  write with a link to its invocation, live or shadow, and a state:
  fresh, stale, missing or unavailable. A press on an output opens its
  write history: a chart for a numeric output, and a list of the writes
  with their invocations. A shadow write has the mark "shadow". The
  service calls and the HA config changes of the agent follow in the list
  "Other HA actions". An old link to the "Changes to HA" tab opens the
  Outputs tab. The inspect area keeps the "Changes to HA" view of all
  agents.
- API: `GET api/agents/{id}/outputs` gives the state of each output
  (`required`, `last_live`, `last_shadow`, `freshness`). The new route
  `GET api/agents/{id}/outputs/{key}/history` gives the writes of one
  output in pages. The new table `output_writes` keeps each live write
  (also a write of the same value) and each shadow write, at most 2000 for
  each output and mode. The audit log has the view `actions`: the changes
  to HA without the writes of `output.set`.
