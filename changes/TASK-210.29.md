- The `/skills` panel of a machine agent shows its skills. The operator adds a
  skill from the shared library or from GitHub, switches a skill on or off, and
  removes it from this agent. Undo puts a removed skill back with its state, at
  its place. Each change shows in `/hagent/skills` with no restart
  (TASK-210.29).
- A skill reference in the `skills` field of a definition has the new optional
  field `enabled`. With `false`, the skill stays in the list, but the agent does
  not get it (TASK-210.29).
