---
id: TASK-210.20
title: Remove or replace the machine MCP Apps view code
status: Done
assignee: []
created_date: '2026-12-10 02:01'
updated_date: '2026-12-31 05:19'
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
- [x] #1 A decision on rich views for machine agents is recorded
- [x] #2 The view code is removed or replaced according to that decision
- [x] #3 Tests and docs match
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-25 operator decision: panels in the chat use A2UI (TASK-270). The view code of MCP Apps and the port mode mcp stay as they are for now. So this task removes nothing. Open: design-machine.md still says that a task removes the view code (sections 8, 9, 9.1 and 17). Change this text after TASK-264.2, which edits the same document.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The decision keeps the view code and the port mode mcp, so no code was removed. The design documents and docs/api.md now say this. Landed as a559fa0e.
<!-- SECTION:FINAL_SUMMARY:END -->
