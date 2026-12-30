---
id: TASK-292.1
title: >-
  Model relay: closed list of request fields, no provider tools and no media by
  URL
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:45'
updated_date: '2026-12-30 18:10'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 473000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The model API of the channel passes request fields that it does not know. The relay must pass only fields that the app can check and price, so that a model call cannot go around the egress list or the budget.

Source: code review of 2026-12-30, findings F1, F3, D1. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The relay refuses a top-level request field that is not in its list, and the answer names the field. A test holds the list for each surface.
- [x] #2 A request for a tool that the provider runs is refused, and the provider gets no request. One test for each surface.
- [x] #3 Media by URL and remote MCP servers are refused.
- [x] #4 A field that changes the price or delays the work is refused or priced. A test covers each one.
- [x] #5 The relay passes only the beta headers of a fixed list.
- [x] #6 `docs/design.md` section 19 and `docs/design-machine.md` section 5.1 state the rule.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "relay"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The relay passes closed lists of fields, tools, media and beta headers for each surface; 19 recorded request shapes of real programs pass. Provider tools, media by URL and remote MCP are refused before the provider gets a request. No call to a real provider. Reviewed by a model of another company. On main as 97176957 with the full check. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
