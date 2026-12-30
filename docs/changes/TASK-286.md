- The default agent ends a shell command, with its children, when the turn that
  waits for it is stopped: at the deadline of an invocation, at the time limit of
  a chat turn and at a stop of the agent. Before, a command that was only
  starting at that moment could run on. A command in the background, or one that
  passed its own `timeout`, still goes on after the turn.
