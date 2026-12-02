---
id: TASK-118
title: 'Goal verifier: explicit turn-end states instead of a fixed rejection count'
status: To Do
assignee: []
created_date: '2026-12-02 07:48'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 161000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator 2026-12-02: the fixed GOAL_RETRIES = 3 (accept the answer after 3 verifier rejections) is arbitrary. A model repeats its answer only when it cannot do what the verifier asks in this turn (blocked, waiting, or a demand that does not fit the turn). Replace the count with explicit turn-end states: the verifier accepts the final answer when the turn made milestone progress, or every open milestone is marked waiting (wait_for_milestone), or the agent declared itself blocked with a reason through a new tool (report_blocked, which feeds the escalate() helper of TASK-109/TASK-86), or a done claim was judged (accepted or not). Otherwise it rejects with a concrete instruction naming those ways out. The output retry count becomes a runaway detector only (about 50). Verifier rejections must not count as repeated answers for DetectLoops, and the harness Goal capability's own retry counting must agree with the agent's output retries (TASK-117 found that raising GOAL_RETRIES changed when turns end).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A turn ends ok only in a recorded state (progress, all waiting, blocked, claim judged); each rejection names the ways out
- [ ] #2 report_blocked records the reason, shows in the goal panel, and feeds the escalation helper
- [ ] #3 The output retry count is a runaway level; a test with a model that repeats the same answer 30 times after rejections shows the turn ends by the runaway rule, and a model that follows the instruction ends ok without any count
- [ ] #4 DetectLoops does not treat verifier rejections as repeated answers (or the interaction is tested and documented)
- [ ] #5 Docs and a changes/ fragment
<!-- AC:END -->
