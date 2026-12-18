# Distil the agent goal from operator intent and close it with a verifier

## Context and Problem Statement

TASK-80 gave a code agent an active goal. The goal came from the
definition field `turns.goal` (an operator goal) or from the `[goal]`
table of `agent.toml` (an own goal of the agent). The goal check of a turn
was the verifier of the harness `Goal` capability. It accepted a final
answer when the plan of the turn had steps and none of them was open.

The live agents showed three problems in the days after the release:

- The agent wrote the plan with the plan tools, and it could rewrite the
  plan at each turn. The live agents closed a plan of 3 steps each hour.
  The check passed, but the work did not move toward completion.
- The agent could set `done = true` in `[goal]` itself. Nothing checked
  that the goal was met.
- The trajectory judge was told not to judge whether the goal was met.
  So no part of a turn compared the work with the intent of the operator.

The operator decided (2026-12-02): a goal is a planning artefact of the
agent, distilled from the intent of the operator. The intent is the
operator instructions (`OPERATOR.md`). There is no operator goal. The
agent cannot edit the goal file directly, and it cannot mark the goal
done. Only a verifier can.

The lead added (2026-12-02): keep the harness `Goal` capability as the
mechanism. The new verifier replaces the plan verifier as its `verify`.

### Terms

| Term | Meaning |
|---|---|
| Goal file | `.hagent/goal.json` in the brain folder of the agent. Only the app writes it. |
| Done criterion | One condition that is true when the goal is met. It quotes the part of the operator instructions that it serves. |
| Distil | Write the goal text and the done criteria from the operator instructions, with the tool `set_goal`. |
| Stale goal | A goal of operator instructions that changed after the agent set it. |
| Claim | The statement of the agent that the goal is met, with evidence for each criterion (`claim_goal_done`). |
| Verifier | The `verify` callable of the harness `Goal` capability. It runs a judge model on a claim and records a verdict. |
| Milestone | A step of the plan of the harness `Planning` capability. The plan persists across turns. |
| Milestone progress | A milestone that the plan held at the start of a turn is completed at its end, or the verifier accepted the goal. |
| Escalation | The goal state after too many turns with no milestone progress. The agent must ask the operator with a request. |

## Decision

1. The agent distils its goal from the operator instructions with
   `set_goal`. Each done criterion has `cites`, a verbatim quote of the
   operator instructions. The tool refuses a quote that the operator
   instructions do not hold. The goal file records the hash of the
   operator instructions.
2. The goal file is a brain path. The file tools, `git__restore` and the
   shell cannot write it. The goal tools are the only way for the agent
   to change it.
3. At the start of each turn, the app compares the hash of the current
   operator instructions with the hash in the goal file. When they
   differ, the goal is stale. The verifier then rejects the final answer
   until the agent distils the goal again, and `claim_goal_done` refuses.
   A missing goal file has the same effect. So each live agent distils its
   goal at its next turn.
4. The agent claims done with `claim_goal_done`: a summary and evidence
   for each criterion, with paths of the working tree. At the final answer,
   the verifier gives a judge model the operator instructions, the goal,
   the criteria, the claim and the evidence files that the app reads
   itself. The judge model is the summary model of the agent with the
   meter purpose `code_goal_verify`, so the meter records it and the
   daily budget applies. The judge says for each criterion whether it is
   met, and whether the goal serves the operator instructions without
   weakening them. The app records the verdict. All criteria met and a
   faithful goal: the goal is done. Else the reasons go back to the agent
   as the retry text of the `Goal` capability. In the turn of a rejection,
   `set_goal` refuses a change of the criteria. In a later turn the agent
   can revise them, but the judge then also gets the criteria of the last
   distil and the criteria and verdict of the last rejected claim. A
   criterion that was dropped or weakened after a verdict found it not met
   is not faithful.
5. The plan holds the milestones of the goal and persists in
   `.hagent/plan.json`. The turn check counts milestone progress, not an
   empty plan. A new, reworded or cancelled step is no progress, and a
   revision of an open goal is no progress either. The agent can mark an
   open milestone as waiting for time or outside data, with the reason
   (`wait_for_milestone`). An idle turn is an ok turn in which the goal
   loop ran, the agent had goal work that it could do (not every open
   milestone waits), and no milestone progressed. The verifier accepts the
   final answer of a turn only in a turn-end state: milestone progress,
   each open milestone waits, a blocker that the agent reported
   (`report_blocked`), or a judged claim (TASK-118). Else it rejects the
   answer and names these ways out. No count of rejections ends a turn
   ok: the output retries (50) and the loop stop of `DetectLoops` are
   runaway limits, and a runaway turn is not ok but counts as an idle
   turn. A turn that a chat message or another reason outside the goal
   woke ends at its answer and is no idle turn. After `turns.goal_stall_turns` idle turns in a row
   (default 6), the goal escalates. The app then starts no goal follow-up turn. The
   verifier rejects the final answer until the agent has filed a request
   in `requests/OPERATOR.md`. A decision of the operator on such a
   request, or a change of the operator instructions, ends the escalation.
   A decision of another kind (for example a package request, which
   needs no approval) does not. A goal file that is present but not
   readable keeps its escalation state, or counts as escalated when the
   app cannot read the state. With the `planning` capability off there
   are no milestones: no nudge and no idle turn.
6. TASK-100 removes `turns.goal` and the `[goal]` table of `agent.toml`.
   An old definition loads, and its next save leaves the field out. An old
   `[goal]` table is ignored, and the agent gets a note with the next
   applied version of `agent.toml`. No database migration is necessary:
   the definition model drops the field when it loads a definition.
7. The trajectory judge gets the goal and its criteria as its review
   focus. It still only steers.

This ADR supersedes the goal source (`turns.goal` and `[goal]`) and the
goal check (the plan verifier) of TASK-80, which design-code-first 11.2
described. The other decisions of
[Make agents code-first](2026-11-28-make-agents-code-first.md) stay.

Tradeoffs:

- Each claim costs one call of the summary model. A rejected claim costs
  one more turn of work. The verifier runs only on a claim, not at each
  final answer.
- The judge reads only the files that the claim names, at most 20 KB each
  and 80 KB in total. A criterion that needs other evidence fails, and
  the agent must name the evidence.
- The quote check is a text match. It proves that a criterion points at
  the operator instructions. It does not prove that the criterion keeps
  their meaning. The judge checks that (`faithful`).
- A goal that waits for outside data (for example a week of readings)
  makes no progress for some turns. The wait mark keeps those turns out of
  the idle count. The agent sets the mark itself, so an agent can mark
  each milestone as waiting and never escalate. The trajectory judge and
  the reasons in the goal panel make that visible.
- The escalation is a request for new operator instructions. TASK-86
  (asynchronous questions to the operator) should replace it with a
  question that needs no change of the instructions.

## Alternatives Considered

- **Keep the plan verifier and add a judge at each final answer.** A
  judge call at each final answer costs more, and the plan check stays
  open to a rewritten plan.
- **Let the judge run inside `claim_goal_done`.** The verdict then comes
  back as a tool result. The lead asked for the harness `Goal` loop, so
  the verdict decides at the final answer. The tool records the claim
  only.
- **Use the harness `TrajectoryJudge` as the verifier.** It reviews a
  trajectory every N requests and steers. It gives no verdict for each
  criterion, and it cannot reject a final answer. So it stays an adviser.
- **A new request kind for an escalation.** The request table limits the
  kinds to `core`, `operator` and `packages`. A new kind needs a table
  rebuild and new UI. A request for new operator instructions already
  fits: a goal that cannot progress usually needs clearer intent.
- **Keep an operator goal next to the distilled goal.** The operator
  decided against it: the operator instructions are the one source of
  intent.

## More Information

- design-code-first section 11.2 ("Goal and plan") describes the turn
  behaviour, and section 19.1 the capabilities.
- `docs/api.md` describes `turns.goal_stall_turns` and the route
  `GET api/agents/{id}/conversation/goal`.
- The code is in `app/src/hagent_app/code/goal.py`.
- TASK-118 replaced the fixed count of 3 rejections with the turn-end
  states. Before it, the verifier accepted the answer at the last output
  retry, so the retry count decided when a turn ended.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`).
