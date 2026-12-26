---
id: TASK-274.1
title: OAuth access and an MCP server for outside programs
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-26 03:26'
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
- [ ] #1 Claude Code connects with claude mcp add and claude mcp login, and calls each tool
- [ ] #2 The consent page always shows, with the host of the client ID, the agents and the permissions
- [ ] #3 A call outside the grant, or after the end of the grant, never reaches the agent: one test for each tool
- [ ] #4 An outside message obeys the budget, shows its program and its person, and cannot answer a question or approve a request
- [ ] #5 A file read stays in a registered repository, also through links
- [ ] #6 The access ends when HA removes or turns off the person
<!-- AC:END -->
