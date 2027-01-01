- The chat shows the texts and the tool calls of the default agent in the order of the
  work. A text before a tool call is a message of its own. Only the last text is the
  answer, and only the answer counts as unread. A room, an invocation and a connected
  program still get one complete text. The channel has the new field `interim` for
  this (TASK-306).
