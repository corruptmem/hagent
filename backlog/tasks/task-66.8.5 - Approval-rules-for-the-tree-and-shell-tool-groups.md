---
id: TASK-66.8.5
title: Approval rules for the tree and shell tool groups
status: To Do
assignee: []
created_date: '2026-11-28 23:12'
labels:
  - code-first
dependencies: []
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.8
priority: medium
type: feature
ordinal: 99000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The conversation of a code agent has the file tools (tree.*) and run_command (shell.run_command) since TASK-66.8.3. The approval rules of the core (needs_approval) match a tool group, <group>.* or a tool name. The agent definition accepts only known tool groups, so no rule can name tree or shell today. An operator who wants a person to approve each command or each write of the tree has no option. Review 66.8.3 N2 records this gap.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The agent definition accepts approval rules that name the groups tree and shell, their tools, and tree.* and shell.*
- [ ] #2 A tree or shell call that a rule names needs approval in the conversation, and a test proves it; a pipeline agent still cannot use these tools
- [ ] #3 The management UI (frontend) can show and edit these rules
- [ ] #4 The help text and docs/api.md describe the new groups
<!-- AC:END -->
