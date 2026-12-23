- A machine agent can send OpenTelemetry traces to its channel
  (`/otel/v1/traces`, OTLP/HTTP). The app stores the spans for 7 days, with
  each model message once, and links them to the inbox item, the messages,
  the model calls and the HA calls of the turn. A span past a limit is
  dropped and counted; it is never an error for the agent. No cost, budget
  or audit value comes from a span.
- The management API returns the turns of a machine agent with a search and
  filters, the span tree of one turn, and the cost and the model calls of
  each turn in the chat entries. The views of the UI come with a later
  change.
- New setting `machine.trace_limits` (Settings, Machine agents, Retention):
  the retention and the limits of the traces, also the trace data that one
  agent can write in one hour.
- The channel refuses a model request with more than 1,000,000 JSON values, or
  with values more than 100 levels deep. Such a body could use gigabytes of
  memory.
