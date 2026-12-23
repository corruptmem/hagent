---
id: TASK-31
title: Built-in admin agent
status: Done
assignee: []
created_date: '2026-11-21 21:24'
updated_date: '2026-11-22 01:14'
labels:
  - app
  - frontend
dependencies:
  - TASK-23
  - TASK-24
  - TASK-26
documentation:
  - docs/design.md
priority: medium
type: feature
ordinal: 31000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A person wants to talk to an agent that helps to build and maintain the other agents: write definitions, analyse rules, knowledge and history, explain costs, and change settings. This task builds that admin agent from generic parts: a new `manage` tool group and a built-in agent definition that uses it. No code is special to the admin agent beyond its default definition.

Safety model: the same as for every other agent.

- The `manage` tools make their changes directly, through the same service code as the management API.
- The approval settings of the definition (`approval.tools`) decide which tool calls need approval. The built-in admin definition requires approval for every `manage` change tool and for no read tool. The person turns approval on or off for each tool in the definition form, as for any agent.
- Approval requests from turns that start in the management UI chat appear in the chat, not on a phone (TASK-23). The approval card for a `manage` change shows the change as a diff.
- There are no other limits: the tools can change any agent (also the admin agent), any scope, the approval settings and the installation settings.
- The admin agent has a budget, as other agents do.

The person can reset the admin agent to its built-in default definition (TASK-32).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 All subtasks are done
- [x] #2 Design sections 5, 7 and 15 (or a new section) describe the manage tool group, proposals and the admin agent
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lead: all subtasks are done. Design section 7.3 describes the admin agent, and section 8 the manage tool group and its approval. The word 'proposals' in AC 2 is out of date: the user replaced proposals with the standard approval flow.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The admin agent is built from generic parts: the manage tool group (25 read tools, 13 change tools, task-31.1 and 31.2) and a built-in definition with a read-only reference store (task-31.3). Changes go through the standard approval flow, with a diff in the approval request. Chat approvals stay in the chat (task-23).
<!-- SECTION:FINAL_SUMMARY:END -->
