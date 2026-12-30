---
id: TASK-293.5
title: 'Agent definition: allowed provider tools for model calls'
status: To Do
assignee: []
created_date: '2026-12-30 04:50'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: medium
type: feature
ordinal: 522000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: an operator who wants one agent to use the web search of the provider, and each other agent to stay closed. This is the second half of the fix of F1.

Today: `machine.egress` of the definition covers the egress proxy only. `providers/relay.py:817-822` checks no tool. The agent form has no such field.

Size: medium.

Source: code review of 2026-12-30, feature S5. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The definition has a list of allowed provider tool kinds (for example `web_search`), empty by default.
- [ ] #2 The relay refuses a request with a provider tool, a remote MCP server or a media URL that the list does not allow, and the refusal names the field.
- [ ] #3 A media URL or a remote MCP server passes only when its host is on the egress list.
- [ ] #4 `GET /self` shows the list, and the cost of a counted tool use is recorded.
<!-- AC:END -->
