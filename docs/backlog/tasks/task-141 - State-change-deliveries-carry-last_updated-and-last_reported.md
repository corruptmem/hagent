---
id: TASK-141
title: State-change deliveries carry last_updated and last_reported
status: Done
assignee:
  - '@builder-141'
created_date: '2026-12-04 12:28'
updated_date: '2026-12-04 12:42'
labels:
  - app
  - scheduler
dependencies: []
priority: medium
ordinal: 184000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Event deliveries of state_changed to agents keep only state, attributes and last_changed of old_state and new_state (scheduler/component.py _slim). An agent cannot tell an attribute-only update or a same-value report from a value change, and cannot merge event times with state reads (the HA tools already return last_updated and last_reported, TASK-41). A live code agent asked for new_state.last_updated. Add both times to each state in the delivery, so the event payload matches the state reads.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each old_state and new_state in a state_changed delivery has last_changed, last_updated and last_reported (last_reported falls back to last_updated when HA omits it, as in the state cache)
- [x] #2 A missing old_state or new_state stays null
- [x] #3 Rule, pipeline and backtest event paths that build the same payload give the same fields, or the task notes why they differ
- [x] #4 The hagent client types and docs (docs/api.md, docs/design.md, client docs) describe the new fields
- [x] #5 Tests cover the payload fields and the fallback
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. scheduler/component.py _slim: add last_updated and last_reported (last_reported and last_changed fall back to last_updated, as State.from_ha).
2. Check the other paths that hand states to agents: router samples and input times, backtest records, rule templates (seen states), shadow overlay, client types.
3. Tests in test_scheduler.py: three times on an attribute-only update, null new_state on removal, fallback without last_reported.
4. Docs: docs/api.md delivery example and bullet, docs/design.md HA state cache, docs/rule-templates.md state object, client Change docstring. Fragment changes/TASK-141.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented _slim with the three times. Tests: test_a_delivered_state_has_the_three_times, test_a_delivered_state_without_last_reported_uses_last_updated.
Other paths (AC3):
- Rules and pipelines receive the same delivery data, so they get the new fields with no change.
- rules/templates.py _seen (template tester and backtest 'states' records) kept only last_changed. Added last_updated and last_reported; TemplateState already holds them.
- backtest/records.py state_data already has all three times.
- router/overlay.py sample states go through State.from_ha, so last_reported falls back to last_updated.
- router/component.py _inputs (prompt 'Input times') keeps last_changed and last_reported only. It is prompt text, docs/api.md documents it as two times, and the brief asks for a small payload. No change.
- Test invocation data comes from the caller; the app builds no state payload there.
- Backtests replay stored invocation data (past.data). Records from before this change keep the old shape (last_changed only).
- Shadow overlay: the latest map now has last_updated, so OverlayEntry.apply moves it to the would-be write time. last_reported stays at the live value, so an overlaid state can show last_reported before last_updated. ha.get_state in shadow mode uses the same apply and already behaves so. No change here; a follow-up can move last_reported too.
Ran touched tests only: test_scheduler, test_changelog, test_shadow_overlay, test_rule_simulation, test_backtest, test_rule_templates (all pass). ruff and mypy clean on touched files.

Lead follow-up: OverlayEntry.apply now moves last_reported with last_updated. It takes the later of the live last_reported and the would-be write time, so an overlaid state never shows last_reported before last_updated. This applies to ha.get_state in shadow mode and to the latest map. Tests: test_get_state_shows_the_would_be_value checks last_reported; new test_the_overlay_keeps_a_later_live_report. docs/api.md shadow overlay bullet updated. test_shadow_overlay passes (58).

Lead: independent review approved (one docs note added). Full check after merge: 4666 passed; 3 client-wheel lock failures fixed by updating the template lock hash, then 73/73 of those files pass.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
State-change deliveries now carry last_updated and last_reported for each old and new state (fallback to last_updated), the rule template states too, and the shadow overlay moves last_reported with last_updated. Verified by new scheduler, overlay and rule simulation tests, an independent review and the full check.
<!-- SECTION:FINAL_SUMMARY:END -->
