- The operator can stop a running turn of a machine agent. "Stop" is next to "Working…"
  in the chat, and on each item that the agent has in the `/inbox` panel. The machine
  goes on, the agent posts no answer, and the next item starts. The item keeps the name
  of the person who stopped it. The new route is
  `POST api/agents/{id}/machine/inbox/{item_id}/stop`. An agent with its own program sees
  the stop at `GET /inbox/<id>` (TASK-293.1).
- The default agent is now the command `agent-cli`, one process for one session. A
  session has a name, can continue, and can start with the history of another one. The
  prompts come from the command line, from stdin (text or JSON lines) or from an inbox
  with a name. The answer goes to stdout, to the operator or to an inbox. A session can
  have limits for the time, the model calls and the cost. The service of a machine
  starts the session `main` (TASK-295.2).
- The default agent keeps a folder for each turn: the message as it came, its files, each
  step, and each large result of a tool. The agent can open them again in a later turn.
  The present history becomes the session `main` at the first start (TASK-295.1).
- `GET /self` of the machine channel and the model list of the management API give the
  `price` of each model: the USD for one million tokens, or null (TASK-295.2).
