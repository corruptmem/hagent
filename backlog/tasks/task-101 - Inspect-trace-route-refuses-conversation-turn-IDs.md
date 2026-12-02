---
id: TASK-101
title: Inspect trace route refuses conversation turn IDs
status: To Do
assignee: []
created_date: '2026-12-02 00:36'
updated_date: '2026-12-02 00:41'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 144000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
GET api/inspect/invocations/{id} matches only 32 hex characters (inspection/api.py _INVOCATION), so the trace of a conversation turn (id code-<agent>-<turn>, TASK-71) returns 404, although docs/api.md says the trace of a turn is at that route. Found when the provider calls of a timed-out turn could not be read.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The trace route accepts code-<agent ID>-<turn ID> and code-<agent ID>-<turn ID>-cache IDs and returns the provider calls of the turn
- [ ] #2 A test covers a conversation turn trace
- [ ] #3 Clicking a conversation row in the Invocations view opens the side panel with the turn details (provider calls, tool calls with their code/arguments and results, cost), like other invocations
<!-- AC:END -->
