---
id: TASK-59
title: 'Make reviews a convention: only the fallback and the wake-up are special'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 21:41'
updated_date: '2026-11-24 21:48'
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
- [ ] #1 Instruction-change and manual reviews, and schedules with review: true, go through the handler chain like other invocations; the review flag is removed or becomes plain schedule data, with a migration for existing schedules
- [ ] #2 The minimum wake-up stays the one special trigger and the fallback the one special handler; the design states whether the wake-up passes through handlers
- [ ] #3 Existing agents keep working after the upgrade: migrated review schedules and handlers still match, tested on a copy of a real database
- [ ] #4 Docs (design, api, ADR) and the hagent-review-loop and hagent-events skills describe the new behaviour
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
