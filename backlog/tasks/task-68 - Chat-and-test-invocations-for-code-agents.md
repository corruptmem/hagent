---
id: TASK-68
title: Chat and test invocations for code agents
status: To Do
assignee: []
created_date: '2026-11-29 11:04'
labels:
  - code-first
dependencies: []
priority: high
ordinal: 100000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On the live system (0.5.0) a chat message to a code agent ends with code_source_unsupported ('code agents do not run chat invocations in this version'), and POST api/agents/{id}/test does the same. So the operator cannot talk to the conversation of a code agent or test its code from the UI. Waker.chat exists (TASK-66.8.1) but no route feeds it. Route chat messages of a code agent to a chat wake reason (a turn of the conversation), and route test invocations to the one-off test worker of TASK-66.8.4 (dry run).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A chat message to a code agent starts a conversation turn with the chat wake reason, under the turn limits, and its reply shows in the chat timeline
- [ ] #2 A test invocation of a code agent runs its code on a one-off test worker as a dry run and returns the result and the would-be writes
- [ ] #3 With code_agents off, both behave as today, and a test proves it
<!-- AC:END -->
