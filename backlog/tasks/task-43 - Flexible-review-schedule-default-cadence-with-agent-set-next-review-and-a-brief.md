---
id: TASK-43
title: >-
  Flexible review schedule: default cadence with agent-set next review and a
  brief
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 14:16'
updated_date: '2026-11-22 15:12'
labels:
  - feature
dependencies: []
priority: high
ordinal: 46000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent's review runs on a fixed cron from its definition. The agent can add extra review timers, but it cannot postpone or skip the next review, and nothing bounds how often reviews run. The management UI also does not show the review schedule or the next review time; the Schedules tab lists only agent-created items. Add a flexible review mode: the definition sets a default interval and a minimum and maximum interval; after each review the next review is due after the default, and the agent can move its next review to any time inside the bounds with a self tool, passing a brief (note and data) that the next review receives. This lets an agent ask for a review after an hour when something needs watching, or not until tomorrow when everything is stable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The definition review section supports a flexible mode with default, minimum and maximum intervals (validated: min <= default <= max), next to the existing cron mode; the existing cron definitions keep working unchanged
- [x] #2 In flexible mode the runtime keeps one pending next review: due at the last review plus the default interval unless the agent set another time; a review after an instruction change still runs at once and also resets the next review
- [x] #3 A self tool sets the next review: a delay or a time, clamped or refused outside the min/max bounds (counted from now, and the result says which), with an optional note and data that reach the next review as caller data (a review brief) and appear in its prompt
- [x] #4 The agent can read its next review time and brief (self.list or the new tool), and the review prompt input shows why the review runs (scheduled, agent-set, instruction change) and the brief
- [x] #5 The management UI shows the review schedule and the next review time and brief: in the agent's Schedules tab and in the definition editor (help text for the new fields)
- [x] #6 docs/design.md section 14 and docs/api.md describe the mode; tests cover the bounds, the reset after each review and after an instruction change, restart persistence of the pending next review, the brief reaching the prompt, and that an extra review timer still works
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Definition: review.mode (cron default | flexible) plus default/min/max_interval_seconds; validate min <= default <= max; defaults keep old definitions valid; regenerate the frontend defaults fixture.
2. Migration 1160_review_next.sql: table review_next (one pending next review per agent: due_at, reason default|agent, note, data, base_at, updated_at).
3. Scheduler: flexible mode uses a date job review:<agent> at the pending due time. Fire consumes the pending review (brief and reason go into data.review), and moves it to now + default. Catch-up applies the existing grace policy; after a fire or a skip the next review is now + default (a skipped brief stays). Definition change resets the pending review only when mode or bounds change; an agent-set time inside the new bounds stays.
4. Router: an awaited review hook before run_turn for each non-dry-run review turn (instruction change, manual, extra review timer). In flexible mode the scheduler consumes the pending review there, resets it to now + default and adds the brief and next due time to the turn data.
5. Tools: self.get_next_review and self.set_next_review (delay_seconds or at, note, data, out_of_bounds clamp|refuse) through a new ToolEnv.reviews store; clamp or refuse against the bounds counted from now; refuse in cron mode or when reviews are off.
6. Inspect API: per-agent review schedule (mode, cron or intervals, next due time, reason, brief, redacted) in GET api/inspect/schedules.
7. UI: Schedules tab review table; definition editor mode and interval fields with help text.
8. Docs: design section 14, api.md. Tests for bounds, resets, restart persistence, brief in prompt, extra timer, scope.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions:
- Units: the three review intervals are in seconds (300 to 2,592,000), as the scheduling limits are. Defaults: 86,400 / 3600 / 259,200. The check min <= default <= max runs in both modes, and the defaults pass it, so old cron definitions load and save without a new version (test_agents_api).
- Each review consumes the pending next review: the flexible review when it fires, and every other non-test review turn through an awaited router hook before the turn (instruction change, manual review, extra review timer). Reason: the AC says the next review counts from the last review. A self.set_next_review call in the same turn comes after the reset and stays (end-to-end test).
- The flexible review fire consumes at fire time, so a refused review (agent off) still sets the next review.
- Missed flexible review: the existing grace policy (run once if less than 600 s late, else skipped_missed). Both ways the next review is due at the start time plus the default; after a skip the brief waits for that next review.
- Definition change: another field moves nothing. New intervals keep an agent-set time inside the new bounds and move a default time to base + new default. Mode cron or reviews off delete the row.
- Pending review and brief stay out of self.list and the stable prompt; two new tools: self.get_next_review (read) and self.set_next_review (clamp default, or refuse). Both bind the agent ID from the invocation. set_next_review refuses mode cron and reviews off in authorize, before any store call.
- AC5: the Schedules tab (all agents and the agent tab) shows the schedule, next review time, reason and brief. The definition editor has the mode and interval fields with help text; it does not show the live next review time.
- Migration 1160_review_next.sql only.

AC5 update: the definition editor now also shows the saved schedule, the next review time with its reason, and the brief of an existing agent (AgentEditor.test.tsx). The agent Schedules tab test checks the review table (AgentTabs.test.tsx).
Evidence: app/tests/test_review_schedule.py (12 tests: bounds, clamp and refuse, reset after a fire and after an instruction change, extra review timer, restart persistence, missed-run policy, definition changes, deletion, end-to-end brief in the prompt through the real router and turn runner); test_agents_api (old definition saves without a version, interval check 422); test_tool_executor (out-of-scope cases for both tools, invocation-agent binding, dry run); test_inspect (review_schedules with redacted brief); frontend Others, AgentTabs, AgentEditor and help completeness tests.
Validation: mise run check exit 0 after git merge impl2 (1797 passed, 5 skipped; frontend 220 passed; integration 43 + 10 passed). One earlier full run failed test_sandbox.py::test_a_file_cannot_pass_the_free_quota under machine load; it passed 3 times alone and the next full runs passed. It does not touch this change.
Proposed follow-ups (not created): (1) an instruction-change review queued right after a scheduled flexible review consumes the brief that the agent just wrote and resets the time; consider a rule for that case. (2) The built-in review prompt does not mention the flexible mode or self.set_next_review; agents learn it from the tool description only.

Review round 1 fixed (commit 68081fa, after merging impl2 with TASK-42; conflicts in tools/stores.py, tools/store_tools.py and test_tool_executor.py resolved by keeping both sides):
- M1: review_next.last_review_at; self.set_next_review bounds the latest time by min(now + max, last review + max). Guarantee in design 14 and help.ts. Test: test_the_agent_cannot_put_its_reviews_off_for_ever.
- M2: a fire moves the due time and keeps the brief; the hook gives the brief to the turn (also for fired reviews) without moving the due time. Test: test_a_fired_review_keeps_the_brief_until_its_turn_starts (refused review keeps the brief).
- L1: in mode flexible an extra review timer less than review.min_interval_seconds after last_review_at is skipped_min_interval. Test: test_an_extra_review_respects_the_minimum_review_interval.
- L2: review_next.consumed_by = invocation ID; a replay does nothing. The router writes the hook output into invocations.request. Tests: replay assertion in the M2 test, invocation row check in the end-to-end test.
- N1 (no floor for a past due time), N3 (rows of agents that are not live go on start, test), N4 (invalid_time, test), N5 (no delete for a cron agent with no row), N6 (brief.written_by, asserted in the prompt). N2 documented in design 14.
- Migration 1160 got two columns (last_review_at, consumed_by). It is not applied anywhere yet; no other number was available.
Validation: mise run check exit 0 (1837 passed, 5 skipped; frontend 223 passed; integration 43 + 10 passed).

Lead: independent review (review-43) found 0 high, 2 medium, 2 low, 6 notes; all fixed (68081fa). Migration 1160 edited in place (unreleased). Lead merged into impl2 with task-42 and task-45 and ran the 0.3.4 release checks.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added review mode flexible: the definition sets default, min and max intervals (validated min <= default <= max; cron stays the default and old definitions load unchanged). The scheduler keeps one pending next review per agent in table review_next (migration 1160) with a date job. Each review consumes it (scheduled fire, or an awaited router hook before every other non-test review turn): the brief goes to that review in data.review.brief with data.review.reason, and the next review is due after the default. New self tools self.get_next_review and self.set_next_review (clamp or refuse outside the bounds counted from now). Missed flexible reviews follow the existing 10-minute grace policy. GET api/inspect/schedules returns review_schedules; the Schedules tab and the definition editor show the schedule, next review time, reason and brief, with help text for the new fields. Design section 14, api.md and app/README.md describe it. Verified with test_review_schedule.py, executor scope cases, inspect, API and frontend tests, and mise run check exit 0.
<!-- SECTION:FINAL_SUMMARY:END -->
