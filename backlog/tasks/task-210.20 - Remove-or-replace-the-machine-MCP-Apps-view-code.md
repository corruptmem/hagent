---
id: TASK-210.20
title: Remove or replace the machine MCP Apps view code
status: To Do
assignee: []
created_date: '2026-12-10 02:01'
labels:
  - machine
  - blocked
dependencies: []
parent_task_id: TASK-210
ordinal: 301000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The machine harness still has the MCP Apps view code from TASK-210.10: /machine/view, /machine/mcp, /view-proxy and the view frame in the UI. The 2026-12-10 channel split (ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md) makes it unused. The operator decided on 2026-12-10 to keep it until a decision on rich views, then remove or replace it in this task.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A decision on rich views for machine agents is recorded
- [ ] #2 The view code is removed or replaced according to that decision
- [ ] #3 Tests and docs match
<!-- AC:END -->
