---
id: TASK-159
title: 'Remove approvals, change requests and the guard judge'
status: To Do
assignee: []
created_date: '2026-12-05 01:10'
labels: []
dependencies:
  - TASK-157
  - TASK-158
ordinal: 202000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator finds approvals and the guard judge too unreliable. Remove approval rules, held calls, the phone accept/reject flow, change requests and the guard judge. The agent owns [core] of agent.toml freely; the installation budget and allowed_models stay as backstops.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Approval rules, held calls (operator.request_call), the accept/reject notification flow, the approval settings and the approvals screens are removed; manage tools run without approval
- [ ] #2 Change requests (requests/core.toml, packages.toml) are removed; the agent edits [core] and env/ directly and the app applies an accepted [core] at once
- [ ] #3 The guard judge (GuardJudge, judge_change, [judge], guard_judge_model) is removed; operator-owned files (OPERATOR.md, .hagent/) stay operator-owned by app enforcement, not by a model
- [ ] #4 Store migrations drop the removed data cleanly and keep the audit log; HA scope checks and the scope tests still hold
- [ ] #5 docs/design.md, docs/design-code-first.md, docs/api.md, the ADRs and skill texts updated
<!-- AC:END -->
