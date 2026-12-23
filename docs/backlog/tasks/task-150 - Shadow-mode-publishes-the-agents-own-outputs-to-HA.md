---
id: TASK-150
title: Shadow mode publishes the agent's own outputs to HA
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 14:37'
updated_date: '2026-12-04 15:01'
labels:
  - app
  - integration
  - shadow
dependencies: []
priority: high
ordinal: 193000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Today a code agent in shadow mode has no output entities in HA: the link leaves them out and the integration removes them, and output.set only records a shadow value. The operator wants shadow mode to limit only changes to external entities (HA service calls and other writes outside the agent). The agent's own outputs and managed devices (TASK-137) are its own entities and must work in shadow mode exactly as in live mode: created in HA, updated, grouped into devices.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 In shadow mode the agent's outputs and managed devices exist in HA and get the values that output.set writes, as in live mode
- [x] #2 HA service calls, admin changes and other writes to entities that are not the agent's own outputs stay recorded only (unchanged)
- [x] #3 A switch between live and shadow no longer removes or recreates output entities; entity IDs and history stay
- [x] #4 Output history, freshness and the Outputs tab treat shadow output writes as real writes; the shadow/writes route and audit still list the recorded external writes
- [x] #5 Link protocol and integration updated with a compatible revision; docs/link.md, docs/api.md, docs/design.md describe the rule; tests cover output entities in shadow mode and a mode switch
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. output.set: shadow_action run (record only for record_own, the default conversation command call).
2. Code runtime: set the outputs of a valid result in both modes; drop the would-be write path (ShadowLog.record_outputs).
3. Link: send outputs and devices of a shadow agent as for a live agent; protocol revision 8 (no new field), integration const and docs.
4. Staleness and Outputs overview: mode-independent; current write = newest live write; old shadow rows count for staleness only; no mode-switch grace; link checks apply in both modes.
5. Docs: link.md, api.md, design.md, design-code-first.md section 16; frontend help texts.
6. Tests: app (output.set and result outputs in shadow, snapshot keeps outputs/devices across switches, freshness, staleness), integration (revision 8 switch keeps registry entry).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. output.set returns shadow_action run (record for record_own); the runtime sets result outputs in both modes; link _link_outputs has no shadow branch; PROTOCOL_REVISION 8 (integration SHADOW_OUTPUTS_REVISION const, no behaviour change: an old app still sends [] for a shadow agent and the integration still removes, by design, because an empty list is also a real delete-all).
Staleness/overview no longer take the mode; mode_since and history.unchanged_since removed. Legacy shadow rows (shadow=1) stay in output_writes and count for the staleness count only, so agents in shadow at upgrade get no stale reason at once.
Not changed (scope): the executor still refuses an approval-gated call of a shadow agent with approval_required before the shadow step, also for output.set. A shadow agent with an approval rule on output thus still differs from live. Left for the lead to decide.
Upgrade note: an agent in shadow at upgrade shows its last live value in HA until its next write.
Tests: touched app tests (test_link, test_outputs, test_output_history, test_code_required_outputs, test_code_shadow, test_shadow_overlay, test_shadow_invisible, test_changelog and the wider code_* set) pass; integration pytest 91 passed; typecheck-integration, ruff, mypy, frontend eslint/prettier/tsc and outputs vitest pass. Full check not run.

Follow-up check: approval-gated calls of a shadow agent (also output.set) stay refused with approval_required; TASK-147 AC4 owns the shadow approval flow, so this task does not change it. mise run test-integration: 91 passed (tests) and 20 passed (tests_ha2611). The generated client library has no diff.

Lead: independent review approved with no findings (no path to external entities; mode switch keeps entities; link rev 8 compatible both ways; TASK-146 holds).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
In shadow mode an agent's own outputs and managed devices are real HA entities, written as in live mode; external writes stay recorded only; mode switches keep entity IDs and history; link revision 8. Verified by app (364), integration and frontend tests and an independent review.
<!-- SECTION:FINAL_SUMMARY:END -->
