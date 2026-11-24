---
id: TASK-59
title: 'Make reviews a convention: only the fallback and the wake-up are special'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-24 21:41'
updated_date: '2026-11-24 23:00'
labels:
  - router
  - pipeline
dependencies: []
ordinal: 68000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
User decision (2026-11-24): the pipeline has one special handler, the fallback (the core model and prompt), which answers when no other handler matches. Reviews are a convention, not a source that bypasses the pipeline. The minimum wake-up is the only special trigger: it invokes the agent periodically when nothing else has invoked it. Today the source 'review' (wake-up, instruction change, manual, schedules with review: true) skips every handler and runs on the main thread, so a forked review handler cannot answer it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Instruction-change and manual reviews, and schedules with review: true, go through the handler chain like other invocations; the review flag is removed or becomes plain schedule data, with a migration for existing schedules
- [x] #2 The minimum wake-up stays the one special trigger and the fallback the one special handler; the design states whether the wake-up passes through handlers
- [x] #3 Existing agents keep working after the upgrade: migrated review schedules and handlers still match, tested on a copy of a real database
- [x] #4 Docs (design, api, ADR) and the hagent-review-loop and hagent-events skills describe the new behaviour
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Keep the source review for the minimum wake-up only. It stays in NO_RULE_SOURCES and skips the handlers. Old review rows in history and in the queue keep their meaning.
2. Add the internal source system for the instruction-change review and the manual review. The link refuses it. It goes through the handler chain. data.review.reason names the review.
3. Schedules with review: true fire with the source schedule and data.review (reason schedule). The flag stays a valid spec field; its only effect is data.review and the wake-up note as request text. No stored row changes, so no migration (1370 stays unused).
4. One helper decides if an invocation is a review (source review, or source system/schedule with data.review). The router (wake-up note text), the turn runner (cost purpose review) and the coalescer (no merge) use it.
5. Update the scheduler, chat, epochs and app follow-ups; tool texts; frontend source words and help.
6. Tests for each AC, including an upgrade test from the 1300/handover fixture.
7. Docs: design 9.1, 9.4, 9.6, 14; api.md; a new ADR; the two skills in the scratchpad.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions (task-59):
- The minimum wake-up keeps the source review and stays in NO_RULE_SOURCES. It skips the handler chain. Old history rows and old queued rows with the source review keep their meaning, so statistics, backtests, the rollback and the start query of the last wake-up need no change.
- New internal source system: the review after a change of instructions and the manual review. The link refuses it (LINK_SOURCES is an allowlist). It goes through the handler chain.
- Schedules with review: true fire with the source schedule and data.review = {reason: schedule}. The flag stays a valid spec field and is now plain schedule data. No stored row changes, so no migration; 1370 stays unused. A SQL strip of the flag would also break the one-off handover, which finds pending handovers by the flag.
- A review is any invocation of the sources review, system or schedule whose data has review.reason (turns.models.review_reason). The router gives such a review the wake-up note when it has no text, the runner gives it the cost purpose review, and coalesce.merge_key returns None for it.
- A handler that answers the instruction-change review now ends the pending review of the epoch (router.clear_review, wired to TurnHistory.clear_review). Else each later turn would queue it again.
- Risk for live agents: a handler with a broad schedule match (for example source == 'schedule') now also answers the fires of a review: true schedule. The docs, the ADR and both skills give the fix (and data.review is not defined). Check the live pipelines before the upgrade.
Evidence: app/tests/test_reviews.py (12 tests), test_chat (manual review through handlers and to the fallback), test_scheduler (review timer is source schedule with data.review), test_turns (cost purpose), test_handlers::test_reviews_after_the_upgrade_follow_the_convention (DB built with migration 1300 and the handover). mise run check passed (2501 passed, 5 skipped; frontend 392 passed; integration 43 + 10 passed).
AC3: the upgrade test uses the migration-1300 fixture, not a copy of a real database. No real database copy was available, and the rules forbid access to the live system. AC3 stays unchecked for the lead.

Rollback: the automatic rollback now leaves out a review (data.review, source system or schedule) that the fallback answered (path agent_turn or fallback). Such a turn is expensive and irregular and would cause false cost rollbacks after the upgrade. A review that a handler answered counts. Test: test_guardrails_rollback::test_reviews_that_the_fallback_answered_do_not_count (fails without the SQL clause). mise run check passed again: 2503 passed, 5 skipped.
AC1 reading: 'with a migration for existing schedules' applies only when a stored row changes. No stored row changes, so 1370 stays unused.

Review fixes (lead review: 2 medium, 4 low):
- M1: the app owns data.review. InvocationRequest.turn_data drops it unless the app made the review (source review or system, or a schedule that the scheduler marked with caller.review = schedule). TurnRunner ends a pending review only for an app review. Tests: test_reviews (only_the_app_writes_data_review, a_forged_review_passes_the_review_guard for invoke and parent), test_turns (parent and invoke turns end nothing).
- M2: the rollback counts every review in the failure and fallback rates. The mean cost leaves out only source system reviews with reason instructions_changed or manual. Schedule reviews count fully. Tests: test_guardrails_rollback (app_reviews_count_for_failures_but_not_for_cost, schedule_reviews_count_fully: a broken handler on a review: true schedule causes a rollback).
- L1: a fork handler ends the instruction-change review only when its fork answers (RuleOutcome.forked, router._fork_answered). Test: test_reviews fork handler, answered and declined.
- L2: _same_follow_up matches instruction-change reviews by epoch across sources. Test: test_reviews a_queued_old_review_is_not_queued_twice.
- L3/L4: the chat timeline gives review (the reason); Trace and chat rows label reviews by reason (reviewText.ts). Tests: frontend Reviews.test.tsx, test_chat timeline review field.
- N1/N2 and docs: design, api, ADR, and the skills hagent-review-loop, hagent-events and hagent-forks (json regenerated).
mise run check passed: 2512 passed, 5 skipped; frontend 396 passed; integration 43 + 10 passed.

Lead: review (2 medium, 4 low) fixed. AC3 on a copy of the live database (backup before 0.4.6): migration 1360 applied, integrity ok, 0 FK violations; review routing evaluated against the live active handler matches: heating review schedule -> its terra review handler; heating and admin system reviews -> fallback; occupancy review handler match rendered a dict (never true), so before deploy the occupancy agent was told (user-approved) to change its matches to data.review is defined / is not defined, which it did. Skills hagent-review-loop, hagent-events and hagent-forks updated to v2 live. Released in 0.4.7 on 2026-11-24.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The fallback is the only special handler and the minimum wake-up the only special trigger. Instruction-change and manual reviews (source system) and review: true schedules (source schedule with data.review) pass the handler chain; the app owns data.review; rollback counts reviews in failure and fallback rates and leaves only app reviews out of the cost mean. Verified by tests, an independent review and its fix round, the full check, the smoke test and a live-database routing check; released in 0.4.7.
<!-- SECTION:FINAL_SUMMARY:END -->
