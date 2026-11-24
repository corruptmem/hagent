---
id: TASK-59
title: 'Make reviews a convention: only the fallback and the wake-up are special'
status: To Do
assignee: []
created_date: '2026-11-24 21:41'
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
