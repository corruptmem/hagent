- The operator can stop a running turn of a machine agent. "Stop" is next to "Working…"
  in the chat, and on each item that the agent has in the `/inbox` panel. The machine
  goes on, the agent posts no answer, and the next item starts. The item keeps the name
  of the person who stopped it. The new route is
  `POST api/agents/{id}/machine/inbox/{item_id}/stop`. An agent with its own program sees
  the stop at `GET /inbox/<id>` and confirms it with an ack. Until then, the chat shows
  "Stop asked": an older agent program does not know the stop (TASK-293.1).
- `POST /messages` of the machine channel takes a `key`. A second post with the same key
  gives the first message, so a program can safely try again. A post to an item that the
  operator stopped fails with `stopped` (TASK-295.2).
- The default agent is now the command `agent-cli`, one process for one session. A
  session has a name, can continue, and can start with the history of another one. The
  prompts come from the command line, from stdin (text or JSON lines) or from an inbox
  with a name. The answer goes to stdout, to the operator or to an inbox. A session can
  have limits for the time, the model calls and the cost. The service of a machine
  starts the session `main` (TASK-295.2).
- The default agent keeps a folder for each turn: the message as it came, its files, each
  step, and each large result of a tool. The agent can open them again in a later turn.
  The present history becomes the session `main` at the first start. For a way back to an
  older agent, run `python -m agent_cli.rollback` first: see "The way back to an older
  agent" in `components/default-template/README.md` (TASK-295.1).
- The journal of the default agent has no text of a prompt, of an answer or of an error of
  the model provider any more. The folder of the turn has the cause (TASK-295.1).
- The default agent ends when a stop of its machine comes at the end of a failed turn. It
  waited for the time limit of systemd before.
- `agentd` is now a small root process of the default agent. It starts the main session
  again after an end or a hang, and the programs of the agent go on in this time, for
  example in tmux. The journal of the machine has the exit code, the memory and the CPU
  time of the processes. `systemctl reload agentd` starts only the main session again
  (TASK-295.3).
- The chat shows a notice when the agent program ends 3 times and does not read its
  messages. The notice has the last lines of the log. It goes away when the agent reads
  its inbox again (TASK-293.19).
- `GET /self` of the machine channel and the model list of the management API give the
  `price` of each model: the USD for one million tokens, or null (TASK-295.2).
- A session of `agent-cli` in a terminal shows if the agent works, waits, is blocked or is
  done, when the terminal knows OSC 7501. `--no-tty` turns this off (TASK-295.4).
- A pause of some seconds of the computer at the start of a command no longer ends the turn
  of the default agent with "the turn took too long". The model gets the cause and decides
  if the command runs again. This text now comes only when the time of the turn is over
  (TASK-295.5).
- The default agent can give work to sub-agents: a second `agent-cli`, Codex, Claude Code or
  pi, each in `tmux`. The end of a sub-agent wakes the agent, also after a failure. Its
  instructions have the commands, the settings and the limits (TASK-295.5).
- An agent no longer misses messages after the database of the app went back to an older
  copy, for example after a restored backup. The app gave the numbers of the inbox items and
  of the room messages a second time, and the agent took the new ones as finished or read.
  Now a new number is never below the start time of the app in milliseconds. So the numbers
  are long, for example `inbox-1798761600000`, and they have gaps. Agents that exist need no
  change (TASK-295).
- An item that waits since an earlier run of the app gets a new number when new work goes
  into it, for example news of a room. An older app does not open the database after this
  update: the way back needs the copy of the data from before the update (TASK-295).
