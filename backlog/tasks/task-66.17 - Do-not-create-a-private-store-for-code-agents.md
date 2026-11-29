---
id: TASK-66.17
title: Retire the private store and analysis workspace for code agents
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-29 13:14'
updated_date: '2026-11-29 13:22'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66
priority: medium
ordinal: 102000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Design-code-first section 18 replaces the private knowledge store of a code agent with knowledge/ in the tree, and the analysis workspace with workspace/. But POST api/agents still creates a private store for a code agent (seen live: the heating code agent got an empty <name>_private store). Do not create one for kind code, and do not offer the private store, memory or analysis workspace tools to a code agent. Shared stores stay attachable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Creating a code agent creates no private store, and a test proves it
- [ ] #2 Pipeline agents keep their private store, and a test proves it
- [ ] #3 In a code turn, a data tool with output_file writes into the working tree through the tree checks, or refuses with a message that names the tree tools; a test proves no write reaches the analysis workspace
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. create_agent: no private store for kind code; _check_stores takes an optional private store ID and runs on every update.
2. copy_agent: a code copy drops the attachment to the private store of the source.
3. check_output refuses output_file for kind code (output_file_retired), and workspace_of refuses kind code as a backstop.
4. Tests: no store for a code agent, pipeline unchanged, copy, output_file refusal (live and shadow), no memory/workspace tools for code.
5. Docs: design-code-first 11.4, 16, 18; api.md; CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Seen live 2026-11-29 11:10: in a code turn, knowledge.read with output_file wrote knowledge/heating-model.md, knowledge/thermal-model.md and state/params.json into the old analysis workspace (<data>/workspaces/<id>), not the repository. The Workspace screen shows these files, and the agent may believe they are in its tree. For code agents, an output_file of a data tool must write into the working tree (for example below workspace/ or the given tree path, through the tree write checks), or the parameter must be refused with a clear message. The Workspace screen for a code agent should show the tree (TASK-66.13.1) or say that the tree replaces it.

Lead, 2026-11-29: the operator wants the private store of existing code agents removed too. Add a start-up migration (or an operator action): for each code agent, delete its private store when it is empty; when it is not empty, keep the store, attach it read only, stop calling it private, and log it. Also allow DELETE of the analysis workspace folder of a code agent to remove the folder itself.
<!-- SECTION:NOTES:END -->
