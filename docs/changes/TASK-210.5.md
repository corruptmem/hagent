- Machine agents answer over AG-UI (TASK-210.5). The app sends each
  invocation as one AG-UI run to the `agui` port that the agent declares
  (channel path `/ports`; the modes `agui` and `mcp`). The result comes
  from the custom event `hagent.result` or the last assistant text, and
  the app checks it against the result schema. The invocation path is
  `machine`. The app records each event of each run. The chat shows the
  runs (text, tool calls in groups, reasoning, errors), and the Inspect
  trace shows the events. A run that the agent starts itself
  (`POST /ui/events`) shows in the chat as a message of the agent.
- MCP Apps views of machine agents show in the chat in a double frame on
  a sandbox origin of each agent (a listener port from 18000 to 18999).
  The view has an opaque origin and a policy that allows no network
  request. The app forwards `tools/call` and `resources/read` of a view
  to the `mcp` port of the agent and records each one in the audit log.
- The management API of a standalone install checks `Origin` and `Host`.
  It refuses a `Host` that is not a UI host (loopback, `link.host`, or
  the new option `ingress.ui_origins`), a foreign `Origin` header, and a
  change with neither `Origin` nor `X-Hagent-UI: 1`. This stops
  cross-site requests and DNS rebinding from other web pages. Scripts
  that change data through the API must send `X-Hagent-UI: 1`. The HA
  app install behind Ingress does not change.
- A machine agent that starts gets time to listen: the first run waits up
  to 60 s for the `agui` port, then fails with `machine_busy`.
- The machine harness now also counts the Incus error "saving config
  file for the container failed" as a full root disk, and starts the
  machine with the disk reserve.
- A machine agent can start at most 600 runs or 512 MiB of run events in
  one hour (`POST /ui/events`, else `429 rate_limited`). The pipeline
  retention deletes the AG-UI runs of a deleted machine agent. The chat
  reads the stored items of an ended run and does not fold its events
  again.
