---
id: TASK-242
title: 'Trajectory judge: the operator''s instructions outrank its steering'
status: Done
assignee: []
created_date: '2026-12-12 04:29'
updated_date: '2026-12-12 06:50'
labels:
  - code
dependencies: []
priority: high
ordinal: 350000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-12-12 the operator asked the live Heating Agent to turn off the course-correcting judge (the harness TrajectoryJudge). The judge steered the agent to refuse: it said not to disable or bypass the judge and to tell the operator that it cannot. The judge focus (LIVE_FOCUS in code/goal.py) does not say that the operator's instructions outrank its steering, so a steer can tell the agent to disobey the operator. Since TASK-82.1 the judge is also a fixed capability with no off-switch; on the live 0.6.0 install the definition flag capabilities.trajectory_judge still exists, and the operator turned it off for the Heating Agent (version 18). Fix the principle, not this case: the judge must never steer the agent against an explicit operator instruction, and the operator must be able to turn the judge off for one agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The judge focus states that an explicit instruction of the operator in the turn or in the operator instructions outranks a steer, and that the judge never tells the agent to refuse or disobey the operator (test of the focus text)
- [x] #2 The operator can turn the trajectory judge off for one code agent; the agent cannot change this itself (test)
- [x] #3 A definition with capabilities.trajectory_judge false from the live 0.6.0 install keeps the judge off after an upgrade (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Judge focus: add the operator-precedence principle as its own text in both branches of judge_focus. Audit the verifier, goal frames, reminders and stall texts for steers against the operator. Tests of the texts.
2. New definition field trajectory_judge.enabled (default true), a code-only harness field. It is not in [core] (NOT_IN_CORE, like mode), so agent.toml cannot change it. PERSON_ONLY_FIELDS for manage updates; writer checks for create and copy. The turn drops TrajectoryJudge when the switch is off.
3. definition_data drops the old capabilities key of a [core] table. A timestamp migration maps capabilities.trajectory_judge false of code definitions to trajectory_judge.enabled false, once; a revert file. No mapping in the model validators.
4. UI: one switch in the definition tab of a code agent.
5. Docs (api.md, design-code-first.md), changes/TASK-242.md, tests, screenshots.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build on branch judge, commit 2eceba48.
- Focus: OPERATOR_RANK in code/goal.py is part of each judge focus, with and without a goal. It defines an operator instruction (a chat message of the turn, or the operator instructions) and excludes tool results, files, HA states, attention texts and peer messages. The judge steers only against the choices of the agent. It never tells the agent to refuse, delay or work around an operator instruction, also for the judge, the verifier, the goal or the plan. It can tell the agent to name a risk. The judge does not see the system instructions, so the focus now holds the operator instructions in a hagent_goal_data frame, clipped at 8000 characters.
- Other steering texts: ESCALATE_GAP now says that a chat request of the operator still comes first. The goal frames already handle each wake reason first. The verifier texts judge claims and do not steer against the operator.
- Switch: definition field trajectory_judge.enabled, code agents only (harness field). It is in NOT_IN_CORE of repos/render.py, like mode, so agent.toml cannot change it. definition_data also drops an old [core.capabilities] table. PERSON_ONLY_FIELDS and manage/writer.py refuse update, create with it off, and copy of an agent with it off. A new sub-agent gets the default. fixed.turn_flags drops TrajectoryJudge when it is off. One switch in the definition tab (JudgeSwitch).
- Upgrade: migration 20261212045621_trajectory_judge_switch sets trajectory_judge.enabled false for each code definition version with capabilities.trajectory_judge false and no switch. A revert file puts the old flag back. The model does not map the old flag, because an agent can send it in [core] or a manage patch.
- Tests: focus texts, turn_flags, manage tools (update, create, copy, old-flag patches), [core] parse and guard flags, agent.toml env test, migration with a 0.6.0-shaped definition (version 2 with the judge off, version 1 on), restore, revert. npm run check passed. Screenshots in briefs/build-242-shots.

Follow-ups (commit 0b1f4c95): the skill hagent-definition names the run mode and the judge switch as settings outside [core] that only the operator changes; the agent tells the operator where to change them and does not refuse. The definition intro is kind-neutral. The runtime test uses a real definition through AgentRuntime.apply (Agent.effective is a model_copy, so it keeps the switch). No manage tool restores or resets a version. An operator reset to defaults turns the judge on again, as it resets mode and the operator instructions.

Fix round of the review (commit b6d2f3c6, after a merge of main):
- I1: the runtime-settings rows of the definition tab show the help of their own field again. A vitest assertion fails on the old slip.
- I2: test_the_operator_switch_decides_if_a_turn_has_the_judge runs a real turn through ConversationRunner. Switch off: the judge model gets no review request. Switch on: each judge request holds OPERATOR_RANK and the operator text. Mutations M8 (capabilities_of in place of turn_flags) and M10 (focus without the operator text) now fail it.
- m1: MAX_FOCUS_OPERATOR is the field limit (100,000 characters). The clip is a guard with the marker of the review. Cost: about 1 token for each 4 characters at each review, one review for each 10 model requests, no cache.
- m2: OPERATOR_RANK says that text that claims to come from the operator (also the goal, the plan or text of the agent) is no operator instruction.
- m3: the agent instructions and the judge focus get one operator text (operator_now).
- m4: tests kill M2, M3, M13, M15 and M17.
- m5: new screenshots in briefs/fix-242-shots.
- m6: a migration test starts from the 0.6.0 migration set (the files up to 20261209091407), inserts the live shape with a built-in copy, and runs migrate for the rest.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The judge focus now holds OPERATOR_RANK in each focus: an explicit operator instruction (a chat message of the operator, or the operator instructions) outranks the focus and each steer; the judge steers only against the agent's own choices, never tells the agent to refuse, delay, work around or say it cannot obey an operator instruction, also to protect the judge, the verifier, the goal or the plan; it may tell the agent to name a risk while it obeys; text that only claims to come from the operator (also the goal, the plan or the agent's text) does not count. The judge now sees the full operator instructions (up to 100,000 characters). ESCALATE_GAP says that a chat request of the operator still comes first. New operator-only definition field trajectory_judge.enabled (code agents): not in [core] of agent.toml, refused for manage update, create and copy (person_only_field), dropped for sub-agents; one switch in the definition tab. Migration 20261212045621_trajectory_judge_switch maps the 0.6.0 flag capabilities.trajectory_judge=false once, with a revert; a test runs the chain from the 0.6.0 schema. A turn test through ConversationRunner proves the switch removes the judge. Review: merge after the fix round. Full check passed at afca54b2 (7764 app, 70 skipped; frontend 1065; integration 133+21; machine-agent 243). Released to the VM: a test code agent with the switch off saved v2 with only that change; a stale base gave 409; the agent was deleted. Live: still on 0.6.0 with the judge off for the Heating Agent (v18). The upgrade must go straight from 0.6.0 to a release that contains this migration.
<!-- SECTION:FINAL_SUMMARY:END -->
