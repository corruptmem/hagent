---
id: TASK-293.5
title: 'Agent definition: allowed provider tools for model calls'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 19:52'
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
- [x] #1 The definition has a list of allowed provider tool kinds (for example `web_search`), empty by default.
- [x] #2 The relay refuses a request with a provider tool, a remote MCP server or a media URL that the list does not allow, and the refusal names the field.
- [x] #3 A media URL or a remote MCP server passes only when its host is on the egress list.
- [x] #4 `GET /self` shows the list, and the cost of a counted tool use is recorded.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "relay"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The definition lists the provider tools that an agent may use (empty by default). The relay refuses each other provider tool, remote MCP server and media address, and names the field. Costs of counted searches are recorded, also when a stream stops early. OpenRouter searches pass only with engines that respect the limit. An older release refuses the new field; a revert file exists. Reviewed by a model of another company. No real provider call in the tests. On main in 4e4b6e01.
<!-- SECTION:FINAL_SUMMARY:END -->
