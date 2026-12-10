---
id: TASK-210.16
title: 'Machine channel: messages and the inbox (replace AG-UI chat)'
status: To Do
assignee: []
created_date: '2026-12-10 01:38'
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
- [ ] #1 The agent posts a message and the chat shows it; a draft that the agent extends shows its text as it grows (test)
- [ ] #2 The agent reads operator messages, answers to its questions, triggers, schedules, wakes and peer messages from its inbox; each item reaches the agent once, also across an app restart (test)
- [ ] #3 A question with choices shows as a pin; the operator answers each open question on its own while the chat stays usable; an expired question tells the agent (test)
- [ ] #4 notify critical sends a phone notification through the existing notification targets, within a rate limit (test)
- [ ] #5 The agui port, /ui/events, /ui/thread and the AG-UI code and run view are removed; docs and api.md updated
<!-- AC:END -->
