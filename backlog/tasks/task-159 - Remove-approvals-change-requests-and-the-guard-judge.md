---
id: TASK-159
title: 'Remove approvals, change requests and the guard judge'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-05 01:10'
updated_date: '2026-12-05 12:12'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Guard: remove the judge model (GuardJudge, judge_change, questions, [judge], guard_model, guard_judge_model); keep the accepted snapshot and the diff check with deterministic rules; operator section and .hagent/ refused by path rules.
2. Change requests: remove change_requests/, requests intake, Requests tab and routes.
3. Approvals: remove approvals/ (move the phone path to pins), executor approval step, definition approval field (parser drops old keys), settings, operator.request_call, manage approvals, routes and screens.
4. Goal stall question via a pin.
5. Link: stop the approval delivery problems; integration stays compatible.
6. One migration: backups, audit rows for pending held calls and requests, drop tables and settings.
7. Frontend, docs (new superseding ADR), client regen, changelog fragment.
<!-- SECTION:PLAN:END -->
