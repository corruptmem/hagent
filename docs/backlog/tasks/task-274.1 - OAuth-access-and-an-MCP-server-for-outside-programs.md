---
id: TASK-274.1
title: OAuth access and an MCP server for outside programs
status: Done
assignee:
  - '@claude'
created_date: '2026-12-26 03:26'
updated_date: '2026-12-26 04:25'
labels: []
dependencies: []
parent_task_id: TASK-274
priority: high
type: feature
ordinal: 442000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A person connects an MCP client such as Claude Code with a sign-in in the browser and picks the agents and the permissions.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Claude Code connects with claude mcp add and claude mcp login, and calls each tool
- [x] #2 The consent page always shows, with the host of the client ID, the agents and the permissions
- [x] #3 A call outside the grant, or after the end of the grant, never reaches the agent: one test for each tool
- [x] #4 An outside message obeys the budget, shows its program and its person, and cannot answer a question or approve a request
- [x] #5 A file read stays in a registered repository, also through links
- [x] #6 The access ends when HA removes or turns off the person
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Verification: test_outside.py, test_outside_service.py and test_login.py cover the grant, the end, the budget, links and a removed person. The real Claude Code signed in with claude mcp login against the real app over HTTPS and called all six tools at b2323065. The official Python client of MCP works too. An independent security review in two rounds found no serious fault; design.md 6.1 gives the two accepted limits. Not checked: claude.ai as a client, and a live system.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
hagent is its own OAuth server for outside programs. HA only confirms the person. An MCP server at /mcp gives six tools, each inside the agents and permissions that the person selected. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
