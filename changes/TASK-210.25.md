- The `/status` panel shows the state of a machine, its CPU, memory and disk
  with their limits, its ports, sub-agents and processes. The values change
  while the panel is open (TASK-210.25).
- The operator can stop, start and restart a machine in the `/status` panel. A
  stopped machine stays off, also after a restart of the app, until the operator
  starts it. Its messages wait in the inbox (TASK-210.25).
