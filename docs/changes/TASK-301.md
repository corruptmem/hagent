- An agent knows the limits of its machine. `hagent-cli self get-limits` shows the limit,
  the use, the peak and the most that a request can get, for memory, disk, CPU and
  processes. It also shows the memory kills: the processes that the kernel stopped because
  the memory of the machine was full (TASK-301).
- An agent gets a message in its inbox after a memory kill, and a warning before its
  memory, disk or processes are used up. The page of the agent shows the memory kills of
  the last 24 hours (TASK-301).
- An agent can ask for a larger machine with `hagent-cli request create-limits`. A person
  approves all of it or a smaller amount, or denies it. The limit changes with no restart
  of the machine, and the approval has an undo (TASK-301).
- The definition field `machine.limits.processes` sets the process limit of one machine
  (TASK-301).
- hagent keeps a limit that a person set only in Incus. An update of the app and a revert
  to a version wrote the limits of the definition before (TASK-301).
