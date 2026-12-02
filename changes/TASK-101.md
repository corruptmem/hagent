- Fix: a conversation row in the Invocations view opens the side panel
  (TASK-101). The trace route `GET api/inspect/invocations/{id}`
  took only IDs of 32 hex characters, so a conversation turn
  (`code-<agent ID>-<turn ID>`) gave 404, and the UI dropped such an ID.
  The route and the UI now take the three ID forms. The panel shows the
  tool calls of the turn with their arguments and results, and the
  provider calls with their cost. Each provider call shows its start time
  and its duration. A failed call shows how long it ran and the output
  tokens that the meter recorded. A text argument with more than one
  line, for example code, shows as plain text. When the trace holds only
  a preview of a call, the panel loads the full arguments and result
  from the conversation routes. The Changes view links a change of a
  conversation turn to its trace.
- A cache compaction run (`code-<agent ID>-<turn ID>-cache`, TASK-99) has
  a trace too. The run has no invocation row: its trace holds its
  provider calls, the result of its compaction and a link to the turn
  that it compacted.
