---
id: TASK-159
title: 'Remove approvals, change requests and the guard judge'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-05 01:10'
updated_date: '2026-12-05 15:14'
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
- [x] #1 Approval rules, held calls (operator.request_call), the accept/reject notification flow, the approval settings and the approvals screens are removed; manage tools run without approval
- [x] #2 Change requests (requests/core.toml, packages.toml) are removed; the agent edits [core] and env/ directly and the app applies an accepted [core] at once
- [x] #3 The guard judge (GuardJudge, judge_change, [judge], guard_judge_model) is removed; operator-owned files (OPERATOR.md, .hagent/) stay operator-owned by app enforcement, not by a model
- [x] #4 Store migrations drop the removed data cleanly and keep the audit log; HA scope checks and the scope tests still hold
- [x] #5 docs/design.md, docs/design-code-first.md, docs/api.md, the ADRs and skill texts updated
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch remove-approvals in 7 commits (8d711bd9 guard judge, 7c81bafa change requests, 0f266530 approvals and stall pin, aae80414 frontend, 480b3200 client, e6fd4165 skill and prompt texts, 85911b04 docs and ADR). Migration 20261205123517_remove_approvals with revert file: backups of approval_requests, approval_answers, code_requests, the two settings and the approval rules; denied audit rows (approvals_removed) for pending items; a pending stall question becomes a pin with the same ID. Live data (read-only): 19 approval requests, 0 pending, 0 stall questions; 5 change requests, 0 pending or applying. Retired tools fail with tool_removed and keep their client signatures. Guarded changes moved to the Code tab. Link hello always sends approval_delivery: []; integration unchanged. Tests: all touched app test files (1917 passed), npm run check (546 passed), ruff, ruff format, mypy strict. Open: dead request_decision wake code left in code/waker.py and code/wakes.py (TASK-160 area); manage changes of another agent are not watched by the automatic rollback and now have no person gate.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Removed approvals, held calls, change requests and the guard judge with their screens, routes and settings. Deterministic path rules protect the operator section, env/uv.lock and non-dependency tables. Reserved packages and person-only manage fields are refused. The stall question is a pin. Migration with backups and a revert file. Review fixes merged; full check green.
<!-- SECTION:FINAL_SUMMARY:END -->
