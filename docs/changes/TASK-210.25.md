- The `/status` panel shows the state of a machine, its CPU, memory and disk
  with their limits, its ports, sub-agents and processes. The values change
  while the panel is open (TASK-210.25).
- The operator can stop, start and restart a machine in the `/status` panel. A
  stopped machine stays off, also after a restart of the app, until the operator
  starts it. Its messages wait in the inbox (TASK-210.25).
- After a stop that failed, the `/status` panel says that the machine still runs.
  The status sensor says the same (TASK-210.25).
- A revert tells the agent about the new version also when its machine is off.
  The agent reads the message at its next start, and the app forwards its ports
  again (TASK-210.25).
- A machine starts again directly after a stop that cut a file download. It also
  keeps its `/hagent` folder: before, it could start without it (TASK-210.25).
