- Machine agents: the definition view shows only the fields that the
  machine path reads (TASK-210.13). These fields are the name, the kind,
  the chat model, the HA scope, the inputs, the outputs, the peer
  limits and `accept_from`, the daily budget, the concurrency and the
  on-failure result.
  Before, it showed most code and pipeline settings.
- Machine agents: the Code tab shows the chat model, and the operator can
  change it there (TASK-210.13). The default agent uses the new model from
  its next run. Each change saves a machine version first, as each
  definition change does.
- Machine agents: a machine definition no longer keeps `scheduling`,
  `tool_results` or `models.cache_lifetime` (TASK-210.13). The machine does
  not read them. A stored value gets its default at the next load, and the
  next save leaves it out.
- `GET api/harnesses`: each descriptor has the new field `shown_fields`
  (TASK-210.13). It is the whitelist of the definition view, or `null`.
- Machine agents: Assist is off (TASK-210.13). The machine harness refuses
  an Assist request with `machine_assist_unsupported`, and a stored
  `assist.enabled: true` loads as `false`. So HA removes the conversation
  entity of a machine agent.
