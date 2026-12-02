- Code agents: the agent distils its goal from the operator instructions
  (TASK-100). The goal tool `set_goal` writes the goal text and the done
  criteria, each with a quote of the operator instructions, to the
  app-owned `.hagent/goal.json`. A change of the operator instructions
  makes the goal stale, and the next turn distils it again. Only a
  verifier marks the goal done: after `claim_goal_done`, the summary model
  checks each criterion against the operator instructions and the
  evidence files (meter purpose `code_goal_verify`), and a rejection goes
  back to the agent. The turn check counts completed milestones of the
  persistent plan instead of an empty plan. The agent can mark a
  milestone as waiting for time or outside data; such turns do not count.
  After `turns.goal_stall_turns` turns (default 6) with goal work and no
  progress, the agent must ask the operator with `requests/OPERATOR.md`.
  After a rejection, the agent cannot change the criteria in the same turn,
  and the verifier sees the criteria of the rejected claim, so a weakened
  criterion is not accepted. The chat screen shows the goal, its criteria,
  the verdicts, the milestone progress and since when a milestone waits.
- Removed: the definition field `turns.goal` and the `[goal]` table of
  `agent.toml` (TASK-100). Old definitions load without the field, and an
  old table is ignored with a note. Each agent distils its goal at its
  next turn.
