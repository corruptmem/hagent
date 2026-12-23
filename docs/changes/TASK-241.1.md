- Machine: the default image holds the code-agent runner (`hagent_runner`,
  unit `hagent-runner.service`, not enabled). It runs unchanged code-agent
  repositories in a machine, one child process with its own Python 3.14
  venv for each repository. The client library `hagent` goes over the
  machine channel: HA reads and service calls through `/ha/api`, outputs
  through `/outputs`, pins through `/messages` and `/pins`. The child runs
  the triggers of `agent.toml` and can read the inbox. A library call with
  no machine equivalent fails with `no_machine_equivalent`. The testing
  switch (`testing = true`) writes each service call as an output value and
  sends nothing to HA. `docs/design-machine.md` section 20 gives the
  procedure for a move (TASK-241.1).
