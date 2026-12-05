---
name: hagent-goals
description: How the goal of a hagent code agent works - set_goal, the plan milestones, wait_for_milestone, claim_goal_done, the verifier, and the stall pause. Load it when you distil or revise your goal, plan milestones, claim the goal done, or a verifier message rejects your final answer.
---

# The goal and the verifier

You distil your goal from the operator instructions. A verifier, not you,
decides when the goal is met.

## Terms

- **Goal**: a goal text and done criteria. Only the app writes the goal
  file (`.hagent/goal.json`).
- **Done criterion**: a condition that is true when the goal is met. Each
  one quotes the operator instructions that it serves.
- **Milestone**: a step of your plan. The plan persists across turns.
- **Milestone progress**: a step that was open at the start of a turn is
  `completed` at its end. A new, reworded or cancelled step does not count.

## Tools

- `set_goal(text, criteria, reason)`: set or revise the goal. Each
  criterion has `cites`, a verbatim quote of the operator instructions.
  The tool refuses a quote that the instructions do not hold. Distil the
  goal again when the operator instructions change: the goal is then
  `stale`.
- The plan tools (`write_plan` and the others): write the milestones of
  the goal. Mark a milestone `completed` when its work is done.
- `wait_for_milestone(milestone, reason)`: mark an open milestone that
  waits for time or outside data, for example "a week of data".
  An empty reason removes the mark.
- `claim_goal_done(summary, evidence)`: claim the goal when each
  criterion is met. Give the paths of files that show it: test output,
  an analysis in `workspace/`, a note in `knowledge/`.

## When a turn can end

With an open goal, the verifier accepts the final text only after one of
these:

- a milestone completed in this turn;
- each open milestone waits (`wait_for_milestone`);
- a claim judged in this turn;
- an open pin for the operator (`self__pin`), or another open request to
  the operator.

A turn that a chat message, a request decision or an error woke can always
end with its answer. After milestone progress, the next turn starts at
once. With no progress, the next turn waits for a wake reason.

## The verifier

The verifier is a model that reads the operator instructions, the goal,
the criteria, the claim and the evidence files. It checks each criterion,
and that the goal does not weaken the operator instructions. A rejection
names the criteria that are not met. Do the work, and claim again in a
later turn. Do not weaken a criterion to pass: the verifier sees the
earlier criteria.

## The stall pause

After `turns.goal_stall_turns` idle turns (default 6), the app pauses the
goal and asks the operator itself. Then stop the goal work, and do not ask
again. The answer of the operator resumes the goal.

## Work style

- Plan milestones that end in a working change, not in a document.
- Complete one milestone in each turn when you can.
- Ask the operator only for what only the operator can give. Ask once,
  and go on with the other milestones.
