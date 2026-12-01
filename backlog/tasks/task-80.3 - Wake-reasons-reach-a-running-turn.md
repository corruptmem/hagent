---
id: TASK-80.3
title: Wake reasons reach a running turn
status: In Progress
assignee:
  - '@builder'
created_date: '2026-11-30 23:59'
updated_date: '2026-12-01 00:16'
labels:
  - code-first
dependencies:
  - TASK-80.2
parent_task_id: TASK-80
priority: high
ordinal: 122000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A long turn must not block new wake reasons. Wake reasons that arrive while a turn runs (chat, errors, schedule, attention, request decisions, commit reminders) go into the running turn before its next model request, with a harness or Pydantic AI built-in way to add a message mid-run. The app marks them as handled by that turn. The chat still shows an answer to each message.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A wake reason that arrives during a turn reaches the model before its next request in the same turn
- [ ] #2 The reason counts as handled by that turn and starts no new turn
- [ ] #3 Each chat message delivered mid-turn gets an answer in the chat
- [ ] #4 The error and attention limits still decide when failures and attention requests enter a turn
- [ ] #5 Docs describe it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Wake.merge; wake_store.extend_turn + turn_rows.extend (reasons, source, chat links).
2. Waker.deliver(agent, turn): admit + split as for a new turn; merge into the running turn's wake in memory and in its record; chat tickets go to running.
3. WakeInbox capability: before_model_request -> deliver -> RunContext.enqueue (lead: prefer enqueue over SystemReminders). Component binds runner.parts.inbox = waker.deliver.
4. Tests (waker and runner), docs, changelog.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built with RunContext.enqueue from before_model_request ('asap' puts it into the request being prepared). A reason after the last request starts the next turn as before. The held-chat text now says the message joins the running turn.
<!-- SECTION:NOTES:END -->
