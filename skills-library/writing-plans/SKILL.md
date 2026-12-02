---
name: writing-plans
description: Break a goal into milestones and steps that span several turns. Use when a goal needs more than one turn or more than a few changes, before you change code, and when you start a turn with an unfinished plan.
license: MIT (see licenses/superpowers-MIT.txt in this library)
---

# Writing plans

Adapted from the `writing-plans` skill of github.com/obra/superpowers (MIT,
copyright 2025 Jesse Vincent). Reframed for an agent that works alone, in
turns: a plan is a goal broken into milestones, and each milestone spans
one or more turns. Your app has its own place and tools for the goal and
the plan; see the app skills for the mechanics.

## Why a plan

A turn ends, and the next turn starts with no memory of your reasoning.
The plan is the only thing that carries your decisions across turns.
Write it for a reader who knows the code base but not what you decided:
which files, which names, which values, which checks prove each step.

## Structure

**Goal.** One sentence: the outcome, not the activity. Then the
**done criteria**: each is a fact that a check can confirm.

**Milestones.** Each milestone is a state that you can check, and that is
useful alone. For each milestone, write:

- the result, in one sentence;
- the **done check**: the command, query or observation that proves it,
  and the output that means "done";
- what it depends on: an earlier milestone, time, or outside data;
- the files or components it changes.

**Steps.** Write steps only for the current milestone. Each step is one
action with a checkable result:

- Write the failing test. Run it and see it fail.
- Write the minimum code that passes it. Run it and see it pass.
- Run the full check. Commit.

## Sizing

- A milestone is the smallest unit that has its own test cycle and that a
  reviewer could accept or reject alone. Put setup, configuration and
  documentation into the milestone that needs them.
- Prefer milestones that fit in one turn. Split a milestone that does not
  fit into two that each leave the system in a working state.
- Some milestones must wait: for days of data, for a season, or for an
  operator decision. Mark such a milestone as waiting, with what it waits
  for and the earliest time to check again. Work on another milestone
  meanwhile.

## What a step contains

A step is ready when only one reasonable implementation follows from it.

- A test step: the test name and its assertions, with the exact values.
- A code step: the exact name, the parameters, the return type and the
  file. You write the body when you do the step.
- A check step: the command and the output that means it passed.

Lines that decide nothing ("handle edge cases", "add validation", "TBD")
are gaps. Fill them or delete them. A plan longer than the code it
describes is a transcript, not a plan.

## At the start of each turn

1. Read the goal and the plan.
2. Run the done check of the current milestone. Do not trust a "done" mark
   from an earlier turn without its evidence.
3. Continue the first milestone that is not done and not waiting.
4. At the end of the turn, update the plan: what is done (with the
   evidence), what is next, and what you learned that changes the plan.

## Self-review

After you write or change the plan:

1. **Coverage:** each done criterion of the goal has a milestone.
2. **Gaps:** each step leads to exactly one reasonable implementation.
3. **Consistency:** names and types agree across milestones.
4. **Risks:** list the inputs or failure modes that no check covers.
   Add a check for the most likely ones.
5. **Proportion:** the plan is short compared with the work.

Fix the problems in place.
