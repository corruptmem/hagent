---
id: TASK-23
title: 'Chat screen in the management UI, with manual review and compaction'
status: To Do
assignee: []
created_date: '2026-11-21 20:51'
updated_date: '2026-11-21 21:26'
labels:
  - app
  - frontend
dependencies:
  - TASK-24
references:
  - app/src/hagent_app/router/component.py
  - app/src/hagent_app/turns/summaries.py
  - app/src/hagent_app/scheduler/component.py
  - frontend/src/screens
documentation:
  - docs/design.md
  - docs/api.md
priority: medium
type: feature
ordinal: 23000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The management UI has no way to talk to an agent. A person can chat only through Assist in HA, or send one dry-run turn with the test invocation (`POST api/agents/{id}/test`). A person also cannot start a review (design section 14) or a compaction (design section 13.1) on demand. They must wait for the schedule or for a size limit.

This task adds a chat screen for each agent in the management UI. Chat turns are real turns: the same tools, scopes, approvals, budget, history and knowledge stores as an Assist conversation. The screen also has two actions: start a review now, and compact the current conversation now.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The management API can start a chat conversation with an agent, send a message, and list the messages of a conversation; docs/api.md describes these endpoints
- [ ] #2 A chat message runs a real agent turn through the router, in the conversation lane, with the scope check, approvals and budget of the agent; rules do not answer chat messages, as for Assist
- [ ] #3 The chat screen shows the conversation, the agent replies, the tool calls of each turn, the cost of each turn, and a link to the invocation trace
- [ ] #4 The chat screen shows a turn that waits for approval, a turn that fails, and a turn that the budget blocks, each with a clear status
- [ ] #5 A "Run review now" action sends an invocation with the source `review` to the agent queue; the screen shows its status and links to its trace
- [ ] #6 The chat, review and compaction actions are refused for an agent that is turned off, with a clear error
- [ ] #7 The API accepts these requests only through the Ingress guard, as for the other management endpoints
- [ ] #8 Tests cover the endpoints, the router path, the review and compaction actions, the refusal cases and the UI screen; tests do not need a live HA or a provider API
- [ ] #9 Design section 9 (invocations) or section 15 and docs/api.md describe chat from the management UI
- [ ] #10 A person can start a new conversation and reopen a recent conversation; the conversation uses the single agent history (TASK-24), with the latest messages of the conversation kept in full
- [ ] #11 A "Compact now" action starts a new history epoch for the agent at once (TASK-24): the summary model compacts the current epoch, and the trace shows the summary that replaced the original text
- [ ] #12 An approval request from a turn that starts in the chat screen, for any agent and any tool, appears in the chat as an approval card with Accept and Reject; the runtime does not send it to a phone or to the approver chain
- [ ] #13 Only a person who may approve for that agent can accept in the chat; a chat approval follows the same expiry, re-check after accept and audit rules as other approvals, and the approvals screen lists it
- [ ] #14 If the chat is closed, the request stays open until it expires and the chat shows it again when the person reopens the conversation
<!-- AC:END -->
