---
id: TASK-210.16
title: 'Machine channel: messages and the inbox (replace AG-UI chat)'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 01:38'
updated_date: '2026-12-25 21:07'
labels:
  - machine
dependencies:
  - TASK-210.15
parent_task_id: TASK-210
priority: high
ordinal: 296000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the message interface of ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md as the spec (TASK-210.15) gives it. The agent posts messages (with drafts it extends) and reads its inbox from the channel; the app never calls into the machine for chat. Operator messages, answers, triggers, schedules, wakes and peer messages go into the inbox. Machine agents use the pins, notifications, HA notification and open-pin sensor of code agents (TASK-158). Remove the AG-UI path of TASK-210.5: the agui port, /ui/events, /ui/thread, machine/agui.py and the AG-UI run view. This also covers the pins, interrupts and wake parts of TASK-210.10.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The agent posts a message and the chat shows it; a draft that the agent extends shows its text as it grows (test)
- [x] #2 The agent reads operator messages, answers to its questions, triggers, schedules, wakes and peer messages from its inbox; each item reaches the agent once, also across an app restart (test)
- [x] #3 A question with choices shows as a pin; the operator answers each open question on its own while the chat stays usable; an expired question tells the agent (test)
- [x] #4 The agui port, /ui/events, /ui/thread and the AG-UI code and run view are removed; docs and api.md updated
- [x] #5 notify critical sends a phone notification through the existing notification targets when the agent has the per-agent opt-in machine.notify_critical; without it the notice goes out as normal; no critical-only cap (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration (timestamp version): machine_messages (machine fields of a code_chat_posts row), machine_inbox (AUTOINCREMENT IDs, lease rows), machine_options, machine_files; drop machine_runs and machine_run_events.
2. Inbox service (machine/inbox.py): put with merges and the 1000-item limit, lease read with long poll and a wake signal, ack, renew, result with the schema check, deadline and failed sweeps, waiters for invocations. Channel routes /inbox. Delivery contract tests, also across an app restart.
3. Message service (machine/messages.py): post, draft PATCH, steps, reads, questions, pins on the code pin store, /pins routes, draft cut (10 min, machine stop), question expiry with a question_expired item. Feature.PINS for machine agents so the pin routes, the link sensor and the notices serve them.
4. Notices: notice none/sent/limited/downgraded at post time; critical keys only to phone targets; new definition field machine.notify_critical (default false).
5. Harness: each invocation becomes one inbox item (section 7.1); insert, release the lane, ensure the machine, wait for ack/result/failure/deadline. Chat route for machine agents returns item_id; refuses model/reasoning_effort; inbox_full 409. Wake items replace the AG-UI reverted wake.
6. Management routes: machine/chat, messages/{id}/answer, machine/inbox, machine/options. Pin routes serve machine agents.
7. Remove AG-UI: agui port mode (bad_request, cleanup of declared agui ports at start), /ui/* answer not_supported, machine/agui.py, agui_runs, endpoint run path, chat/inspection/retention reads, frontend RunView. channel_version 2.
8. Options (/messages/options) and attachments (/files, management upload and download) as late slices (spec 5.7.7, 5.7.8).
9. Small UI change: machine chat shows agent messages with growing drafts, steps, questions as pins with answer buttons, operator messages to the inbox.
10. docs/api.md, spec notes for gaps, changes/TASK-210.16.md, touched tests, ruff, mypy, npm run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 operator decisions: D4 critical notices are per-agent opt-in, no cap of their own (shared runaway notice limit still applies). D5: the mcp port mode and the MCP Apps view code stay; this task removes only the agui mode and the AG-UI code. TASK-210.20 handles the view code later.

2026-12-10 fix round (review of TASK-210.16). Fixed B1, B2, S1 to S8, N1 to N4, N7 and N8. The chat route and the pin reply route accept a body with no model choice. A stop of the app keeps a waiting chat invocation. Uploads reserve their room, so concurrent uploads never pass a limit. Only machine/files.py deletes file content. The question_expired item goes in the transaction of the expiry. An ack takes the valid items and lists the refused items. Operator messages and answers follow the retention rule of the agent posts (code_retention, turn_days and turns_per_agent). pytest-timeout stops a test after 300 s.

Follow-ups, not in this task: N5, the channel has no rate limit on cheap reads (GET /inbox?wait=0, GET /messages) and text posts. N6, MachineComponent.chat_item polls the database every 20 ms; a future on the inbox put would replace the poll. The file prune leaves empty agent folders in machine-files. TASK-210.19: the library must post a result for each invocation item, because the app refuses a plain ack of it, and it must read the refused list of an ack.

2026-12-10: merged into main (15059a35, fix 286a118c for the shape-key test). Full check green: 5829+ app tests, 709 frontend, integration 132+21. Not deployed: the image agent needs TASK-210.19.

2026-12-25 backlog review at 6339f742. Criteria 1 to 3 and 5: test_machine_chat.py (draft, lease, restart, question, expiry, critical opt-in), test_machine_inbox_routing.py and test_machine_a2a.py. Criterion 4: machine/agui.py is gone, the port mode agui gives bad_request, and design-machine.md sections 5 and 8 say so. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Messages and the inbox replace the AG-UI chat. The tests of the chat, the inbox and the routing prove each criterion.
<!-- SECTION:FINAL_SUMMARY:END -->
