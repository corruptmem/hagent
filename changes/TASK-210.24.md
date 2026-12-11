- The `/logs` panel shows the log of a machine: the output of the agent and of
  the other services. It filters by source and by lowest level, and follows the
  new lines until the operator scrolls up. The app reads the log from the
  machine when the panel is open, and stores nothing (TASK-210.24).
- The default agent writes the level of each log line, so warnings and errors
  have their colour in the panel. This needs a new machine image (TASK-210.24).
